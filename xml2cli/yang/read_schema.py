"""Offline data tree for queries. State must never become a writable config root."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from xml2cli.board_registry import FAMILY_IHUB, BoardInfo, get_board
from xml2cli.profiles.sr_os import SR_CONF_NS
from xml2cli.yang.tree_parser import TreeMode, TreeModule, parse_data_file


@dataclass(slots=True)
class ReadNode:
    namespace: str | None
    state: bool = False
    keys: tuple[str, ...] = ()
    children: dict[str, ReadNode] = field(default_factory=dict)


# Resolve by root name for both combined and per-module SR OS trees.
_IHUB_MODULES = {
    "configure": "sr-conf",
    "state": "sr-state",
    "alarms": "bbf-alarm-management",
    "netconf": "notifications",
    "netconf-state": "ietf-netconf-monitoring",
    "yang-library": "ietf-yang-library",
    "modules-state": "ietf-yang-library",
}

# pyang prints prefixes, not module names, on augmented nodes.
_PREFIX_MODULES = {
    "hw": "ietf-hardware",
    "if": "ietf-interfaces",
    "ip": "ietf-ip",
    "sys": "ietf-system",
    "rt": "ietf-routing",
    "v4ur": "ietf-ipv4-unicast-routing",
    "v6ur": "ietf-ipv6-unicast-routing",
    "yp": "ietf-yang-push",
    "eth": "ethernet",
    "dot1x": "ieee802-dot1x",
    "bbf-cpu-rs": "bbf-hardware-cpu-resource",
    "bbf-ncs-tcpka": "bbf-netconf-server-tcp-keep-alives",
    "bbf-hw-ext": "bbf-hardware-extension",
    "bbf-hw-xcvr": "bbf-hardware-transceivers",
    "bbf-sim": "bbf-software-image-management-one-dot-one",
    "bbf-if-port-ref": "bbf-interface-port-reference",
    "bbf-if-usg": "bbf-interface-usage",
    "bbf-if-pm": "bbf-interfaces-performance-management",
    "bbf-subif": "bbf-sub-interfaces",
    "bbf-subif-tag": "bbf-sub-interface-tagging",
    "bbf-qos-cls": "bbf-qos-classifiers",
    "bbf-qos-pol": "bbf-qos-policies",
    "bbf-qos-pol-subif": "bbf-qos-policies-sub-interfaces",
    "bbf-qos-plc": "bbf-qos-policing",
    "bbf-qos-tm": "bbf-qos-traffic-mngt",
    "bbf-xpon-onu-s": "bbf-xpon-onu-state",
    "bbf-xpon-onu-auth": "bbf-xpon-onu-authentication",
    "bbf-fiber-rogue": "bbf-fiber-rogue-nodes",
    "bbf-l2-d4r": "bbf-l2-dhcpv4-relay",
    "bbf-l2-fwd": "bbf-l2-forwarding",
    "bbf-pppoe-ia": "bbf-pppoe-intermediate-agent",
    "bbf-xpongemtcont-gemport-pm": "bbf-xpongemtcont-gemport-performance-management",
    "clock-frequency": "nokia-conf-clock-frequency",
    "ip-aug": "nokia-ip-aug",
    "route-aug": "nokia-routing-aug",
    "syslog-aug": "nokia-syslog-aug",
    "nokia-ipfix": "nokia-ipfix",
    "nokia-ipv4-sppr": "nokia-ipv4-address-spoofing-prevention",
    "nokia-ipv6-sppr": "nokia-ipv6-address-spoofing-prevention",
    "nokia-hwbm": "nokia-hardware-board-mode",
    "nokia-disk": "nokia-hardware-disk-resource",
    "nokia-hw-ext": "nokia-hardware-extension",
    "nokia-hw-ext-alarm": "nokia-hardware-external-alarm",
    "nokia-fan": "nokia-hardware-fan",
    "nokia-mvlan-ti": "nokia-mgntvlan-termination-itf",
    "nokia-ncs": "nokia-netconf-server",
    "nokia-radius": "nokia-radius",
    "nokia-radius-oper-auth": "nokia-radius-operator-auth",
    "nokia-ext-aaa": "nokia-sdan-ext-aaa-aug",
    "nokia-sdan-hw-duid": "nokia-sdan-hardware-duid",
    "nokia-sdan-xpon-al": "nokia-sdan-xpon-alarm",
    "nokia-ncm": "nokia-sdan-netconf-monitoring",
    "nokia-sdan-vmac-host-id-aug": "nokia-sdan-vmac-host-id-aug",
    "nokia-sw-activation-log": "nokia-software-package-data",
    "nokia-sw-dgst-verify": "nokia-software-digital-signature-verification",
    "nokia-swm-ext": "nokia-software-image-management-extension",
    "tfcm2": "tailf-confd-monitoring",
    "tncm": "tailf-netconf-monitoring",
    "tacm": "tailf-acm",
}

_NAMESPACES = {
    "sr-conf": SR_CONF_NS,
    "sr-state": "urn:nokia.com:sros:ns:yang:sr:state",
    "notifications": "urn:ietf:params:xml:ns:netmod:notification",
    "ethernet": "urn:ieee:params:xml:ns:yang:ethernet",
    "ethernet-mounted": "urn:ieee:params:xml:ns:yang:ethernet-mounted",
    "bbf-fiber-onu-emulated-mount": "urn:bbf:params:xml:ns:yang:bbf-fiber-onu-emulated-mount",
    "bbf-fiber-rogue-nodes": "urn:broadband-forum-org:yang:bbf-fiber-rogue-nodes",
    "bbf-netconf-server-tcp-keep-alives": "urn:broadband-forum-org:yang:bbf-netconf-server-tcp-keep-alives",
    "nokia-ip-aug": "urn:ietf:params:xml:ns:yang:nokia-ip-aug",
    "nokia-ip-aug-mounted": "urn:ietf:params:xml:ns:yang:nokia-ip-aug-mounted",
    "nokia-routing-aug": "urn:ietf:params:xml:ns:yang:nokia-routing-aug",
    "nokia-radius": "urn:aul:params:xml:ns:yang:nokia-radius",
    "onus-from-template": "http://www.nokia.com/Fixed-Networks/BBA/yang/onus-from-template",
    "confd_dyncfg": "http://tail-f.com/ns/confd_dyncfg/1.0",
    "tailf-configuration-policy": "http://tail-f.com/yang/configuration-policy",
    "tailf-aaa": "http://tail-f.com/ns/aaa/1.1",
    "tailf-kicker": "http://tail-f.com/ns/kicker",
    "tailf-netconf-extensions": "http://tail-f.com/ns/netconf/extensions",
    "tailf-netconf-monitoring": "http://tail-f.com/yang/netconf-monitoring",
    "tailf-acm": "http://tail-f.com/yang/acm",
    "tailf-progress": "http://tail-f.com/ns/progress",
    "tailf-rollback": "http://tail-f.com/ns/rollback",
    "tailf-tls": "http://tail-f.com/ns/tls",
    "tailf-confd-monitoring": "http://tail-f.com/yang/confd-monitoring",
    "ieee802-dot1q-cfm": "urn:ieee:std:802.1Q:yang:ieee802-dot1q-cfm",
    "ieee802-dot1x": "urn:ieee:std:802.1X:yang:ieee802-dot1x",
}


def _namespace(module: str) -> str | None:
    if module in _NAMESPACES:
        return _NAMESPACES[module]
    if module.startswith(("ietf-", "iana-")):
        return f"urn:ietf:params:xml:ns:yang:{module}"
    if module.startswith("bbf-"):
        return f"urn:bbf:yang:{module}"
    if module.startswith("nokia-"):
        return f"http://www.nokia.com/Fixed-Networks/BBA/yang/{module}"
    return None


def _augment_module(prefix: str, modules: set[str]) -> str:
    for suffix in ("-frommounted", "-mounted"):
        if prefix.endswith(suffix):
            base = prefix.removesuffix(suffix)
            return _PREFIX_MODULES.get(base, base) + "-mounted"
    if prefix in modules or prefix in _NAMESPACES or prefix in {
        "bbf-xponani", "bbf-xponvani", "nokia-ietf-system-aug"
    }:
        return prefix
    return _PREFIX_MODULES.get(prefix, "")


def read_tree(board_id: str, mode: TreeMode = "standard") -> ReadNode:
    return _read_tree(get_board(board_id), mode)


@lru_cache(maxsize=12)
def _read_tree(board: BoardInfo, mode: TreeMode) -> ReadNode:
    # BoardInfo includes the snapshot path, so a new release cannot reuse stale nodes.
    path = board.tree_all_path if mode == "all" and board.tree_all_path else board.tree_path
    modules = parse_data_file(path, mode)
    names = {module.name for module in modules}
    root = ReadNode(None)
    for module in modules:
        _add_module(root, module, names, board.family == FAMILY_IHUB)
    return root


def _add_module(root: ReadNode, module: TreeModule, names: set[str], ihub: bool) -> None:
    stack = [(-1, root)]
    for line in module.lines:
        while stack[-1][0] >= line.indent:
            stack.pop()
        parent = stack[-1][1]
        if parent is root and line.indent != module.root_indent:
            continue
        if line.is_choice or line.is_case:
            # Choice/case are schema-only: their children go directly on the parent.
            continue
        name = line.local_name or line.name
        if ihub:
            ns = _namespace(_IHUB_MODULES.get(name, "")) if parent is root else parent.namespace
        elif line.prefix:
            ns = _namespace(_augment_module(line.prefix, names))
        else:
            ns = _namespace(module.name)
        # Leafref expressions also contain brackets, but only lists have keys.
        keys = tuple(k.split(":")[-1] for k in line.keys) if line.is_list else ()
        node = ReadNode(ns, parent.state or line.is_state, keys)
        parent.children[name] = node
        stack.append((line.indent, node))
