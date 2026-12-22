"""Read-only Lightspan eCLI commands, using the project's actual board trees."""

import xml.etree.ElementTree as ET
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from xml2cli.api import create_app
from xml2cli.board_registry import list_boards
from xml2cli.conversion import convert_cli_to_xml, convert_cli_to_xml_auto
from xml2cli.deploy import rpc_operation_xml, split_rpc_documents
from xml2cli.xml_parser import NETCONF_NS

NC = f"{{{NETCONF_NS}}}"
HW = "{urn:ietf:params:xml:ns:yang:ietf-hardware}"
SYS = "{urn:ietf:params:xml:ns:yang:ietf-system}"
SHOW_HW = "show hardware-state component state oper-state"


def read(command, board=None, mode="standard"):
    if board:
        xml, errors = convert_cli_to_xml(command, board, mode)
    else:
        xml, errors, _ = convert_cli_to_xml_auto(command, mode)
    assert not errors
    rpc = ET.fromstring(xml)
    assert rpc.tag == NC + "rpc" and len(rpc) == 1
    return rpc[0]


def test_hardware_state_via_web_auto():
    client = TestClient(create_app())
    result = client.post("/api/cli2xml", json={"content": SHOW_HW}).json()
    assert result["errors"] == []
    assert result["board"] == "NT-LMNT-A"
    op = ET.fromstring(rpc_operation_xml(result["xml"]))
    assert op.tag == NC + "get"
    assert op[0].attrib == {"type": "subtree"}
    component = op.find(f"{NC}filter/{HW}hardware-state/{HW}component")
    assert [child.tag for child in component] == [HW + "name", HW + "state"]
    assert component[0].text is None
    assert component[1][0].tag == HW + "oper-state"


def test_detect_profile_uses_requested_tree():
    client = TestClient(create_app())
    # channel-termination-defects also exists on NT in 2703; forwarders is
    # exclusive to the full LT tree on both supported releases.
    query = {"content": "show forwarders", "yang_tree": "all"}
    result = client.post("/api/detect-profile", json=query).json()
    assert result["board"] == "LWLT-C"
    assert client.post("/api/cli2xml", json=query).json()["board"] == result["board"]


@patch("ncclient.manager.connect")
def test_web_query_dispatches_only_reads_and_returns_both_replies(connect):
    client = TestClient(create_app())
    result = client.post("/api/cli2xml", json={
        "content": SHOW_HW + "\nshow running-config system hostname",
    }).json()
    connect.assert_not_called()
    session = connect.return_value.__enter__.return_value
    session.dispatch.side_effect = [
        "<rpc-reply><data><oper-state>enabled</oper-state></data></rpc-reply>",
        "<rpc-reply><data><hostname>NT1</hostname></data></rpc-reply>",
    ]
    response = client.post("/api/deploy", json={
        "content": result["xml"], "content_format": "xml", "transport": "netconf",
        "host": "example.invalid", "port": 832, "username": "operator",
        "board": result["board"],
    }).json()
    assert response["success"]
    assert [call.args[0].tag for call in session.dispatch.call_args_list] == [
        NC + "get", NC + "get-config",
    ]
    assert "enabled" in response["details"][0] and "NT1" in response["details"][1]


@pytest.mark.parametrize("board", list_boards(), ids=lambda b: b.board_id)
@pytest.mark.parametrize("mode", ["standard", "all"])
def test_board_read_paths(board, mode):
    if board.family == "IHUB":
        op = read("show state port 1/2/1 oper-state", board.board_id, mode)
        ns = "{urn:nokia.com:sros:ns:yang:sr:state}"
        assert op[0][0].tag == ns + "state"
        assert op[0][0][0].findtext(ns + "port-id") == "1/2/1"
    else:
        op = read(SHOW_HW, board.board_id, mode)
        assert op[0][0].tag == HW + "hardware-state"
    assert op.tag == NC + "get"


@pytest.mark.parametrize("command", ["show system hostname", "show running-config system hostname"])
def test_config_uses_running(command):
    op = read(command)
    assert op.tag == NC + "get-config"
    assert op.find(f"{NC}source/{NC}running") is not None
    assert op.find(f"{NC}filter/{SYS}system/{SYS}hostname") is not None


def test_running_config_without_filter_and_ihub_config():
    op = read("show running-config")
    assert op.tag == NC + "get-config" and len(op) == 1
    op = read("show configure card 1 admin-state")
    assert op.tag == NC + "get-config"
    assert op[1][0].tag == "{urn:nokia.com:sros:ns:yang:sr:conf}configure"
    assert op[1][0][0][0].text == "1"


def test_list_selection_quoting_and_augment():
    op = read('show hardware-state component "state" software software | nomore')
    assert op[0][0][0][0].text == "state"
    assert op[0][0][0][1].tag == "{urn:bbf:yang:bbf-software-image-management-one-dot-one}software"
    assert len(op[0][0][0][1][0]) == 0
    assert read('show hardware component "Slot & 1" class')[1][0][0][0].text == "Slot & 1"
    assert len(read("show hardware-state component name")[0][0][0]) == 1
    component = read("show hardware-state component Chassis name")[0][0][0]
    assert len(component) == 1 and component.findtext(HW + "name") == "Chassis"
    assert len(read("show hardware-state component")[0][0][0]) == 0


def test_ro_under_rw_and_partial_keys():
    op = read("show alarms alarm-inventory alarm-type power description")
    assert op.tag == NC + "get"
    alarm = op[0][0][0][0]
    assert [child.tag.split("}")[1] for child in alarm] == [
        "alarm-type-id", "alarm-type-qualifier", "description"
    ]
    assert alarm[0].text == "power" and alarm[1].text is None


def test_lt_and_augment_auto_detection():
    xml, errors, board = convert_cli_to_xml_auto(
        "show interfaces-state interface PON1 channel-termination pon-id-display"
    )
    assert board == "LWLT-C" and not errors
    assert ET.fromstring(xml)[0][0][0][0][1].tag == "{urn:bbf:yang:bbf-xpon}channel-termination"
    op = read("show xpongemtcont-state gemports gemport actual-gemport-id")
    assert op[0][0].tag == "{urn:bbf:yang:bbf-xpongemtcont}xpongemtcont-state"
    assert read("show onus onu ONT1 onu-management-state configuration-error").tag == NC + "get"
    op = read("show interfaces interface PON1 channel-pair specific-polling-period")
    ns = "{http://www.nokia.com/Fixed-Networks/BBA/yang/nokia-sdan-if-xpon-aug}"
    assert op[1][0][0][1][0].tag == ns + "specific-polling-period"


def test_running_config_on_lt_state_reports_operation_error():
    xml, errors, board = convert_cli_to_xml_auto("show running-config xpongemtcont-state")
    assert not xml and board == "LWLT-C"
    assert "状态数据" in errors[0]


def test_batch_is_separate_ordered_reads():
    xml, errors, board = convert_cli_to_xml_auto(
        SHOW_HW + "\nshow running-config system hostname", "all"
    )
    assert not errors and board == "NT-LMNT-A"
    docs = [ET.fromstring(doc) for doc in split_rpc_documents(xml)]
    assert [doc[0].tag for doc in docs] == [NC + "get", NC + "get-config"]
    assert [doc.get("message-id") for doc in docs] == ["1", "2"]


@pytest.mark.parametrize("invalid", [
    "show",
    "show running-config hardware-state",
    "show hardware-state compnent",
    "show system hostname more",
    'show hardware component "unterminated',
    "show interfaces interface PON1 channel-termination manual-rogue-test-start",
    "system hostname changed",
])
def test_invalid_or_mixed_batch_cannot_generate_partial_payload(invalid):
    xml, errors = convert_cli_to_xml(SHOW_HW + "\n" + invalid, "LWLT-C")
    assert not xml and errors and "第 2 行" in errors[0]
