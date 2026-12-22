"""Classify device replies and redact sensitive fields before returning them."""

from __future__ import annotations

import re

from lxml import etree

MASK = "********"
_SECRET = (
    r"password|passwd|secret|passphrase|private-key|key-value|shared-key|"
    r"authentication-key|auth-key|community-string|token|api-key"
)
_SECRET_NAME = re.compile(rf"(?:^|[-_])(?:{_SECRET})(?:-hash)?$", re.I)
_SECRET_LINE = re.compile(
    rf"""(?im)(\b(?:{_SECRET})(?:-hash)?\b["']?[ \t:=]+)[^\r\n]+"""
)
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_CLI_ERROR = re.compile(
    r"(?im)^\s*(?:%\s*)?(?:error|invalid|unknown command|syntax error|failed|failure|"
    r"permission denied|access denied|incomplete command|ambiguous command|"
    r"minor|major|critical|fatal|bad command|command not found)\b"
    r"|\b(?:commit|configuration|operation|command|validation) failed\b"
)


def mask_text(text: str) -> str:
    return _SECRET_LINE.sub(r"\g<1>" + MASK, _ANSI.sub("", text))


def cli_reply(command: str, raw: str, complete: bool) -> tuple[str, str]:
    # Ignore the shell echo when detecting errors (e.g. descriptions containing "failed").
    lines = _ANSI.sub("", raw).replace("\r\n", "\n").replace("\r", "\n").strip().splitlines()
    if lines and lines[0].strip() == command:
        lines.pop(0)
    output = "\n".join(lines)
    if _CLI_ERROR.search(output):
        status = "error"
    elif not complete:
        status = "unknown"
        output += "\n未收到完整的设备提示符（超时或连接中断），请核对设备状态。"
    else:
        status = "success"
    return status, mask_text(output.strip())


def rpc_reply(raw: str) -> tuple[str, str]:
    """Preserve the device's namespaces and message ID, including rpc-error details."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, remove_comments=True)
    try:
        root = etree.fromstring(raw.encode(), parser)
    except etree.XMLSyntaxError:
        return "unknown", "未收到有效的 NETCONF XML 回包，请核对设备状态。"
    if etree.QName(root).localname not in {"rpc-reply", "ok", "rpc-error"}:
        return "unknown", "收到非预期的 XML 响应，请核对设备状态。"
    status = "success"
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        name = etree.QName(node).localname
        if name == "rpc-error":
            severity = node.findtext("{*}error-severity", "").strip()
            if severity != "warning":
                status = "error"
            elif status == "success":
                status = "warning"
        for attr in node.attrib:
            if _SECRET_NAME.search(etree.QName(attr).localname):
                node.set(attr, MASK)
        if node.text:
            if _SECRET_NAME.search(name) and node.text.strip():
                node.text = MASK
            elif name == "error-message":
                node.text = mask_text(node.text)
    etree.indent(root, space="  ")
    return status, etree.tostring(root, encoding="unicode")
