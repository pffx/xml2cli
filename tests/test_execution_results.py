"""Execution reporting must not retry operations or disclose credentials."""

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from xml2cli.api import create_app
from xml2cli.deploy import DeviceTarget, deploy_events, deploy_to_device


RPC = '<rpc xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"><commit/></rpc>'
OK = '<rpc-reply message-id="1"><ok/></rpc-reply>'
ERROR = """<rpc-reply message-id="2" xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
  <rpc-error><error-severity>error</error-severity>
  <error-tag>invalid-value</error-tag><error-message>Bad VLAN</error-message>
  </rpc-error></rpc-reply>"""
TARGET = DeviceTarget("example.invalid", 22, "operator", "login-pass", "cli")


def steps(events):
    return [event for event in events if event["type"] == "step"]


@patch("ncclient.manager.connect")
def test_netconf_stream_returns_xml_and_stops_on_error(connect):
    session = connect.return_value.__enter__.return_value
    session.dispatch.side_effect = [OK, ERROR]
    response = TestClient(create_app()).post("/api/deploy/stream", json={
        "content": RPC * 3, "content_format": "xml", "transport": "netconf",
        "host": "example.invalid", "port": 831, "username": "operator",
    })
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    events = [json.loads(line) for line in response.iter_lines()]
    assert events[0]["total"] == 3
    assert [e["status"] for e in steps(events)] == ["success", "error", "skipped"]
    assert "<ok" in steps(events)[0]["output"]
    assert "invalid-value" in steps(events)[1]["output"]
    assert "Bad VLAN" in steps(events)[1]["output"]
    assert events[-1]["type"] == "done" and events[-1]["status"] == "error"
    assert events[-1]["counts"]["skipped"] == 1
    assert session.dispatch.call_count == 2


@patch("ncclient.manager.connect")
def test_netconf_warning_then_timeout_preserves_status(connect):
    from ncclient.operations import RaiseMode
    from ncclient.operations.errors import TimeoutExpiredError
    from ncclient.operations.rpc import RPCReply

    session = connect.return_value.__enter__.return_value
    session.dispatch.side_effect = [
        RPCReply(ERROR.replace(">error<", ">warning<")), TimeoutExpiredError("timeout"),
    ]
    target = DeviceTarget("example.invalid", 831, "operator", "login-pass")
    events = list(deploy_events(RPC * 3, content_format="xml", target=target))
    assert session.raise_mode == RaiseMode.NONE
    assert [e["status"] for e in steps(events)] == ["warning", "unknown", "skipped"]
    assert events[-1]["status"] == "unknown"
    assert session.dispatch.call_count == 2


@patch("ncclient.manager.connect")
def test_query_stream_keeps_xml_and_does_not_send_writes(connect):
    session = connect.return_value.__enter__.return_value
    session.dispatch.return_value = "<rpc-reply><data><hostname>NT1</hostname></data></rpc-reply>"
    client = TestClient(create_app())
    query = client.post("/api/cli2xml", json={"content": "show system hostname"}).json()
    response = client.post("/api/deploy/stream", json={
        "content": query["xml"], "content_format": "xml", "transport": "netconf",
        "host": "example.invalid", "port": 832, "username": "operator",
    })
    events = [json.loads(line) for line in response.iter_lines()]
    assert steps(events)[0]["label"] == "get-config"
    assert "<hostname>NT1</hostname>" in steps(events)[0]["output"]
    assert events[-1]["status"] == "success"
    session.dispatch.assert_called_once()
    assert session.dispatch.call_args.args[0].tag.endswith("}get-config")


@patch("ncclient.manager.connect")
def test_mask_sensitive_reply_before_stream_or_legacy_details(connect):
    session = connect.return_value.__enter__.return_value
    session.dispatch.return_value = """<rpc-reply xmlns:s="urn:demo"><data>
        <s:password>private-password</s:password><secret>private-secret</secret>
        <key-value>private-key</key-value><name>LT1</name></data></rpc-reply>"""
    result = deploy_to_device(RPC, content_format="xml",
                              target=DeviceTarget("example.invalid", 831, "x", "login-pass"))
    assert result.success and "LT1" in result.details[0]
    assert "private-" not in str(result.details)
    assert "********" in result.details[0]


@patch("paramiko.SSHClient")
def test_incremental_cli_feedback_and_failure(client):
    channel = client.return_value.invoke_shell.return_value
    channel.recv_ready.return_value = True
    channel.recv.side_effect = [
        b"Welcome\nOLT# ", b"configure description failed-link\r\nOK\r\nOLT# ",
        b'password "private value"\r\nError: invalid value\nOLT# ',
    ]
    stream = deploy_events('configure description failed-link\npassword "private value"\ncommit',
                           content_format="cli", target=TARGET)
    first = next(event for event in stream if event["type"] == "step")
    assert first["status"] == "success" and "OK" in first["output"]
    assert channel.sendall.call_count == 1
    rest = list(stream)
    assert "private value" not in str(rest)
    assert [e["status"] for e in steps(rest)] == ["error", "skipped"]
    assert "invalid value" in steps(rest)[0]["output"]
    assert channel.sendall.call_count == 2
    client.return_value.close.assert_called_once()


@pytest.mark.parametrize("partial", ["", "partial reply"])
@patch("paramiko.SSHClient")
def test_no_prompt_is_not_success(client, partial):
    with patch("xml2cli.deploy._read_until_prompt", side_effect=["OLT#", partial]):
        events = list(deploy_events("set x\ncommit", content_format="cli", target=TARGET))
    assert [e["status"] for e in steps(events)] == ["unknown", "skipped"]
    assert partial in steps(events)[0]["output"]
    assert events[-1]["status"] == "unknown"
    assert client.return_value.invoke_shell.return_value.sendall.call_count == 1


@patch("paramiko.SSHClient")
def test_login_failure_no_commands_sent(client):
    client.return_value.connect.side_effect = OSError("Cannot log in with login-pass")
    events = list(deploy_events("show version\ncommit", content_format="cli", target=TARGET))
    assert "login-pass" not in str(events)
    assert events[-1]["status"] == "error"
    assert events[-1]["counts"]["skipped"] == 2
    client.return_value.invoke_shell.assert_not_called()


@patch("paramiko.SSHClient")
def test_ssh_login_timeout_skips_every_command(client):
    with patch("xml2cli.deploy._read_until_prompt", return_value="Waiting for prompt"):
        events = list(deploy_events("one\ntwo", content_format="cli", target=TARGET))
    assert events[-1]["counts"]["skipped"] == 2
    client.return_value.invoke_shell.return_value.sendall.assert_not_called()
