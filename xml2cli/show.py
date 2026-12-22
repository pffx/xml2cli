"""Translate Lightspan eCLI show paths to NETCONF reads, following nLightOps."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from difflib import get_close_matches

from xml2cli.xml_parser import NETCONF_NS
from xml2cli.yang.read_schema import ReadNode

_WORD = re.compile(r'"((?:[^"\\]|\\.)*)"|([^\s"]+)')


def _words(command: str) -> list[tuple[str, bool]]:
    """Keep quotes significant: component "state" is a key, not a child."""
    words = []
    pos = 0
    while pos < len(command):
        if command[pos].isspace():
            pos += 1
            continue
        if command[pos] == "|":  # eCLI display modifiers, e.g. | nomore
            break
        match = _WORD.match(command, pos)
        if not match or (match.end() < len(command) and not command[match.end()].isspace()):
            raise ValueError("show 命令中的双引号未闭合或缺少空格")
        quoted = match[1] is not None
        value = re.sub(r"\\(.)", r"\1", match[1]) if quoted else match[2]
        if not value:
            raise ValueError("列表键不能为空")
        words.append((value, quoted))
        pos = match.end()
    return words


@dataclass
class Step:
    name: str
    node: ReadNode
    values: list[str]


def resolve_show(command: str, root: ReadNode) -> tuple[bool, list[Step]]:
    """Resolve the path before validating the operation so board detection can use it."""
    words = _words(command)
    if not words or words[0] != ("show", False):
        raise ValueError("查询和配置命令请分开转换")
    if len(words) == 1:
        raise ValueError("show 需要查询路径，例如 show hardware-state component state oper-state")
    running = words[1] == ("running-config", False)
    pos = 2 if running else 1
    steps: list[Step] = []
    node = root
    while pos < len(words):
        name = words[pos][0]
        pos += 1
        if name not in node.children:
            path = " ".join(step.name for step in steps) or "根节点"
            close = get_close_matches(name, node.children, n=3)
            hint = f"，可能是：{', '.join(close)}" if close else ""
            if node is root and "configure" in node.children:
                hint = "，IHUB 请使用 show configure ... 或 show state ..."
            raise ValueError(f"{path} 下没有可查询节点 '{name}'{hint}")
        node = node.children[name]
        values = []
        while len(values) < len(node.keys) and pos < len(words):
            value, quoted = words[pos]
            if not quoted and value in node.children:
                break
            values.append(value)
            pos += 1
        steps.append(Step(name, node, values))
    return running, steps


def show_rpc(command: str, root: ReadNode, message_id: int) -> str:
    running, steps = resolve_show(command, root)
    state = bool(steps and steps[-1].node.state)
    if running and state:
        raise ValueError("状态数据不能使用 running-config，请直接使用 show 查询")
    rpc = ET.Element("rpc", {"xmlns": NETCONF_NS, "message-id": str(message_id)})
    op = ET.SubElement(rpc, "get" if state else "get-config")
    if not state:
        ET.SubElement(ET.SubElement(op, "source"), "running")
    if steps:
        parent = ET.SubElement(op, "filter", {"type": "subtree"})
        parent_ns = NETCONF_NS
        for i, step in enumerate(steps):
            if i:
                previous = steps[i - 1]
                if step.name in previous.node.keys[:len(previous.values)]:
                    # The requested leaf is already present as a content-match key.
                    continue
            ns = step.node.namespace
            if not ns:
                raise ValueError(f"无法确定 '{step.name}' 的 YANG 命名空间，请核对板卡模型")
            parent = ET.SubElement(parent, step.name)
            if ns != parent_ns:
                parent.set("xmlns", ns)
                parent_ns = ns
            # Select missing keys alongside descendants so each result row
            # retains its identity. A terminal list selects the whole entry.
            following = steps[i + 1].name if i + 1 < len(steps) else None
            for j, key in enumerate(step.node.keys):
                if j < len(step.values):
                    ET.SubElement(parent, key).text = step.values[j]
                elif following and key != following:
                    ET.SubElement(parent, key)
    ET.indent(rpc, space="  ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(rpc, encoding="unicode")
