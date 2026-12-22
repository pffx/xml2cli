"""Deploy generated CLI or NETCONF XML to a remote device."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from xml2cli.conversion import convert_cli_to_xml, convert_xml_to_cli
from xml2cli.replies import MASK, cli_reply, mask_text, rpc_reply
from xml2cli.xml_parser import local_name, parse_rpc

ContentFormat = Literal["cli", "xml"]
Transport = Literal["netconf", "cli"]

_RPC_PATTERN = re.compile(r"<rpc\b[^>]*>.*?</rpc>", re.DOTALL | re.IGNORECASE)

# Older confd/Nokia peers often offer only ssh-rsa host keys; paramiko 3+ drops it by default.
_LEGACY_SSH_KEY_ALGORITHMS = (
    "ssh-rsa",
    "rsa-sha2-512",
    "rsa-sha2-256",
    "ssh-ed25519",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
)


def _configure_legacy_ssh() -> None:
    """Allow ssh-rsa host keys for older NETCONF/SSH peers (e.g. confd)."""
    import paramiko
    from cryptography.hazmat.primitives import hashes
    from paramiko.rsakey import RSAKey

    paramiko.Transport._preferred_keys = _LEGACY_SSH_KEY_ALGORITHMS
    paramiko.Transport._preferred_pubkeys = _LEGACY_SSH_KEY_ALGORITHMS

    # paramiko 5 removed ssh-rsa from _key_info; without this, host-key verify
    # raises KeyError('ssh-rsa') after KEX when the peer only offers ssh-rsa.
    key_info = dict(paramiko.Transport._key_info)
    key_info["ssh-rsa"] = RSAKey
    key_info["ssh-rsa-cert-v01@openssh.com"] = RSAKey
    paramiko.Transport._key_info = key_info

    # paramiko 5 dropped SHA-1 from RSAKey.HASHES; legacy peers sign KEX with
    # algorithm name "ssh-rsa" (PKCS1v15 + SHA-1), causing verify_ssh_sig to fail.
    rsa_hashes = dict(RSAKey.HASHES)
    rsa_hashes["ssh-rsa"] = hashes.SHA1
    rsa_hashes["ssh-rsa-cert-v01@openssh.com"] = hashes.SHA1
    RSAKey.HASHES = rsa_hashes


@dataclass(frozen=True, slots=True)
class DeviceTarget:
    host: str
    port: int
    username: str
    password: str
    transport: Transport = "netconf"


@dataclass(frozen=True, slots=True)
class DeployResult:
    success: bool
    message: str
    details: tuple[str, ...] = ()


def split_rpc_documents(xml_content: str) -> list[str]:
    matches = _RPC_PATTERN.findall(xml_content.strip())
    if matches:
        return matches
    stripped = xml_content.strip()
    return [stripped] if stripped else []


def rpc_operation_xml(rpc_xml: str) -> str:
    document = parse_rpc(rpc_xml)
    for child in document.root:
        return ET.tostring(child, encoding="unicode")
    raise ValueError("RPC document has no operation element")


def prepare_deploy_payload(
    content: str,
    *,
    content_format: ContentFormat,
    transport: Transport,
    board: str | None,
    yang_tree: Literal["standard", "all"] = "standard",
) -> tuple[ContentFormat, str]:
    if transport == "netconf":
        if content_format == "xml":
            return "xml", content
        if not board:
            raise ValueError("NETCONF 下发 CLI 时需要指定板卡")
        xml_output, errors = convert_cli_to_xml(content, board, yang_tree=yang_tree)
        if not xml_output:
            detail = "; ".join(errors) if errors else "CLI 转 XML 失败"
            raise ValueError(detail)
        return "xml", xml_output

    if content_format == "cli":
        return "cli", content
    if not board:
        raise ValueError("CLI 下发 XML 时需要指定板卡")
    cli_lines, errors = convert_xml_to_cli(content, board, yang_tree=yang_tree)
    if not cli_lines:
        detail = "; ".join(errors) if errors else "XML 转 CLI 失败"
        raise ValueError(detail)
    return "cli", "\n".join(cli_lines)


def deploy_to_device(
    content: str,
    *,
    content_format: ContentFormat,
    target: DeviceTarget,
    board: str | None = None,
    yang_tree: Literal["standard", "all"] = "standard",
) -> DeployResult:
    """Collect the same events as the streaming API for existing callers."""
    details = []
    for event in deploy_events(
        content, content_format=content_format, target=target, board=board, yang_tree=yang_tree
    ):
        if event["type"] == "step":
            if target.transport == "netconf":
                reply = event["output"] or event["status"]
                detail = f"RPC {event['index']}: {reply}"
            else:
                detail = f"命令 {event['index']}: {event['label']} [{event['status']}]\n{event['output']}"
            details.append(detail.strip())
        elif event["type"] == "done":
            success = event["status"] in ("success", "warning")
            return DeployResult(success, event["message"], tuple(details))
    raise RuntimeError("执行结果不完整")


def deploy_events(
    content: str,
    *,
    content_format: ContentFormat,
    target: DeviceTarget,
    board: str | None = None,
    yang_tree: Literal["standard", "all"] = "standard",
) -> Iterator[dict]:
    """Run a batch once, in order. Never retry an unconfirmed write."""
    started = time.monotonic()
    netconf = target.transport == "netconf"
    protocol = "NETCONF" if netconf else "SSH"
    counts = dict(success=0, warning=0, error=0, unknown=0, skipped=0)
    items = []
    status = "success"
    message = ""

    def safe_error(exc: Exception) -> str:
        text = str(exc) or type(exc).__name__
        if target.password:
            text = text.replace(target.password, MASK)
        return mask_text(text)

    try:
        _, payload = prepare_deploy_payload(
            content,
            content_format=content_format,
            transport=target.transport,
            board=board,
            yang_tree=yang_tree,
        )
        if netconf:
            for doc in split_rpc_documents(payload):
                operation = rpc_operation_xml(doc)
                items.append((local_name(ET.fromstring(operation).tag), operation))
        else:
            items = [(mask_text(line.strip()), line.strip()) for line in payload.splitlines() if line.strip()]
        if not items:
            raise ValueError("没有可执行的命令或 RPC")
    except (ValueError, KeyError, ET.ParseError, OSError) as exc:
        yield dict(type="done", status="error", counts=counts, elapsed=0, message=safe_error(exc))
        return

    yield dict(type="start", total=len(items), protocol=protocol)
    session = _netconf_session if netconf else _cli_session
    completed = 0
    try:
        _configure_legacy_ssh()
        with session(target) as execute:
            yield dict(type="connected", protocol=protocol)
            for index, (label, command) in enumerate(items, 1):
                yield dict(type="running", index=index, label=label)
                try:
                    outcome, output = execute(command)
                except Exception as exc:
                    # A transport error after sending is not evidence of rejection.
                    outcome, output = "unknown", f"未能确认执行结果：{safe_error(exc)}"
                counts[outcome] += 1
                completed = index
                yield dict(type="step", index=index, label=label, status=outcome, output=output)
                if outcome in ("error", "unknown"):
                    status = outcome
                    message = f"{protocol} 第 {index} 条" + ("执行失败" if status == "error" else "结果未确认")
                    break
                if outcome == "warning":
                    status = "warning"
    except Exception as exc:
        status = "error"
        message = f"{protocol} 会话异常：{safe_error(exc)}"

    for index in range(completed + 1, len(items) + 1):
        counts["skipped"] += 1
        yield dict(type="step", index=index, label=items[index - 1][0], status="skipped", output="")
    if not message:
        message = f"{protocol} 已执行 {completed} 条" + ("，含警告" if status == "warning" else "")
    yield dict(type="done", status=status, counts=counts, message=message,
               elapsed=round(time.monotonic() - started, 2))


@contextmanager
def _netconf_session(target: DeviceTarget):
    from ncclient import manager
    from ncclient.operations import RaiseMode
    from ncclient.xml_ import to_ele

    with manager.connect(
        host=target.host,
        port=target.port,
        username=target.username,
        password=target.password,
        hostkey_verify=False,
        allow_agent=False,
        look_for_keys=False,
        timeout=30,
    ) as session:
        # Keep the complete rpc-reply even when the device returns rpc-error.
        session.raise_mode = RaiseMode.NONE

        def execute(operation: str) -> tuple[str, str]:
            return rpc_reply(str(session.dispatch(to_ele(operation))))

        yield execute


@contextmanager
def _cli_session(target: DeviceTarget):
    import paramiko

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    channel = None

    try:
        client.connect(
            hostname=target.host,
            port=target.port,
            username=target.username,
            password=target.password,
            look_for_keys=False,
            allow_agent=False,
            timeout=30,
        )
        channel = client.invoke_shell(width=200, height=48)
        channel.settimeout(30)
        if not _has_prompt(_read_until_prompt(channel, timeout=15)):
            raise TimeoutError("登录后未收到设备提示符，未发送命令")

        def execute(line: str) -> tuple[str, str]:
            channel.sendall((line + "\n").encode("utf-8"))
            output = _read_until_prompt(channel, timeout=30)
            return cli_reply(line, output, _has_prompt(output))

        yield execute
    finally:
        if channel is not None:
            channel.close()
        client.close()


def _read_until_prompt(channel, *, timeout: float) -> str:
    deadline = time.monotonic() + timeout
    chunks = bytearray()
    while time.monotonic() < deadline:
        if channel.recv_ready():
            data = channel.recv(65535)
            if not data:
                break
            chunks.extend(data)
            if _has_prompt(chunks[-512:].decode("utf-8", errors="replace")):
                break
        elif channel.closed is True:
            break
        else:
            time.sleep(0.1)
    return chunks.decode("utf-8", errors="replace")


def _has_prompt(text: str) -> bool:
    last = text.rstrip().rsplit("\n", 1)[-1].strip()
    return last.endswith((">", "#", "$")) and "<" not in last
