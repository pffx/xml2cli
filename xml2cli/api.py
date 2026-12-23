"""FastAPI application for xml2cli web UI."""

from __future__ import annotations

import json
import logging
import os
import secrets
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from urllib.error import HTTPError, URLError

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from xml2cli.board_registry import active_root, get_board, use_root
from xml2cli.conversion import (
    board_info_dict,
    convert_cli_to_xml,
    convert_cli_to_xml_auto,
    convert_xml_to_cli,
    convert_xml_to_cli_auto,
    detect_board_from_cli,
    detect_board_from_xml,
    list_boards,
)
from xml2cli.deploy import DeviceTarget, deploy_events, deploy_to_device
from xml2cli.yang.catalog import validate_selection
from xml2cli.yang.update import board_catalog, local_version, major_version, revision, update_models


class BoardSelection(BaseModel):
    revision: str = Field(min_length=1, max_length=32)
    boards: list[str] = Field(min_length=1, max_length=256)


class ConvertRequest(BaseModel):
    content: str = Field(..., min_length=1)
    board: str | None = None
    yang_tree: Literal["standard", "all"] = "standard"


class Xml2CliResponse(BaseModel):
    cli: list[str]
    errors: list[str]
    board: str | None = None


class Cli2XmlResponse(BaseModel):
    xml: str
    errors: list[str]
    board: str | None = None


class BoardsResponse(BaseModel):
    boards: list[dict[str, Any]]


class DetectBoardResponse(BaseModel):
    board: str | None


class DeployRequest(BaseModel):
    content: str = Field(..., min_length=1)
    content_format: Literal["cli", "xml"]
    host: str = Field(..., min_length=1)
    port: int = Field(..., ge=1, le=65535)
    username: str = Field(..., min_length=1)
    password: str = ""
    transport: Literal["netconf", "cli"] = "netconf"
    board: str | None = None
    yang_tree: Literal["standard", "all"] = "standard"

    def target(self) -> DeviceTarget:
        return DeviceTarget(
            host=self.host.strip(), port=self.port, username=self.username.strip(),
            password=self.password, transport=self.transport,
        )


class DeployResponse(BaseModel):
    success: bool
    message: str
    details: list[str] = Field(default_factory=list)


async def _pin_models(request: Request):
    # Status polling must see a just-published release, even if the request
    # started while the update worker was still running.
    if request.url.path.startswith("/api/yang/"):
        yield
        return
    with use_root(active_root()):
        yield


def _authorize_update(request: Request) -> None:
    # A custom header prevents cross-origin form submissions. Never take a
    # download URL, filesystem path or device credentials from the browser.
    if request.headers.get("X-Yang-Update") != "1":
        raise HTTPException(403, "请通过工具页面更新模型")
    token = os.getenv("XML2CLI_YANG_UPDATE_TOKEN")
    if token:
        supplied = request.headers.get("Authorization", "")
        if not secrets.compare_digest(supplied.encode(), f"Bearer {token}".encode()):
            raise HTTPException(403 if supplied else 401, "请输入正确的模型更新令牌")
        return
    if os.getenv("XML2CLI_YANG_ALLOW_NO_TOKEN") == "1":
        return
    if not request.client or request.client.host not in {"127.0.0.1", "::1"}:
        raise HTTPException(403, "仅限本机更新；远程更新请先在服务端配置 XML2CLI_YANG_UPDATE_TOKEN")


def _check_board(board_id: str | None) -> None:
    if board_id:
        try:
            get_board(board_id)
        except KeyError:
            raise HTTPException(400, "板卡不存在或已移除，请刷新页面并重新选择") from None


def create_app() -> FastAPI:
    app = FastAPI(title="xml2cli", version="0.2.0", dependencies=[Depends(_pin_models)])
    web_dir = Path(__file__).resolve().parent.parent / "web"
    update_lock = Lock()
    state = {"status": "idle", "message": ""}

    def run_update(selection: BoardSelection | None):
        try:
            message = update_models(
                lambda text: state.update(message=text),
                selection.boards if selection else None,
                selection.revision if selection else None,
            )
            state.update(status="success", message=message)
        except HTTPError as exc:
            state.update(status="error", message=f"模型服务器返回 HTTP {exc.code}，请检查内网连接")
        except (URLError, TimeoutError, ConnectionError):
            state.update(status="error", message="无法连接模型服务器，请检查服务端内网或 VPN")
        except ValueError as exc:
            state.update(status="error", message=str(exc))
        except Exception:
            logging.getLogger(__name__).exception("YANG update failed")
            state.update(status="error", message="更新失败，原模型已保留，请检查服务日志")
        finally:
            update_lock.release()

    @app.get("/api/yang/version")
    def yang_version(response: Response):
        response.headers["Cache-Control"] = "no-store"
        progress = state.copy()
        root = active_root()
        with use_root(root):
            metadata = local_version()
        return {
            **progress,
            "revision": revision(root),
            "version": major_version(metadata),
            "estimated": metadata.get("estimated", False),
        }

    @app.get("/api/yang/boards")
    def discover_boards(response: Response):
        response.headers["Cache-Control"] = "no-store"
        try:
            return board_catalog()
        except HTTPError as exc:
            raise HTTPException(502, f"模型服务器返回 HTTP {exc.code}，请检查内网连接") from None
        except (URLError, TimeoutError, ConnectionError):
            raise HTTPException(502, "无法连接模型服务器，请检查服务端内网或 VPN") from None
        except ValueError as exc:
            raise HTTPException(502, str(exc)) from None

    def enqueue(background_tasks: BackgroundTasks, selection: BoardSelection | None = None):
        if not update_lock.acquire(blocking=False):
            raise HTTPException(409, "已有模型更新任务正在运行")
        state.update(status="running", message="正在检查版本…")
        background_tasks.add_task(run_update, selection)
        return state.copy()

    @app.post("/api/yang/update", status_code=202)
    def start_update(request: Request, background_tasks: BackgroundTasks):
        _authorize_update(request)
        return enqueue(background_tasks)

    @app.put("/api/yang/boards", status_code=202)
    def save_boards(request: Request, selection: BoardSelection, background_tasks: BackgroundTasks):
        _authorize_update(request)
        if selection.revision != revision(active_root()):
            raise HTTPException(409, "板卡清单已变化，请重新打开板卡管理")
        try:
            validate_selection(selection.boards)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return enqueue(background_tasks, selection)

    @app.get("/api/boards", response_model=BoardsResponse)
    def get_boards() -> BoardsResponse:
        return BoardsResponse(boards=[board_info_dict(board) for board in list_boards()])

    @app.get("/api/profiles", response_model=BoardsResponse)
    def get_profiles() -> BoardsResponse:
        return get_boards()

    @app.post("/api/xml2cli", response_model=Xml2CliResponse)
    def api_xml2cli(request: ConvertRequest) -> Xml2CliResponse:
        _check_board(request.board)
        if request.board:
            board_id = request.board
        else:
            board_id = detect_board_from_xml(request.content)
            if board_id is None:
                return Xml2CliResponse(
                    cli=[],
                    errors=["无法根据 XML 内容自动识别板卡类型"],
                    board=None,
                )
        cli_lines, errors = convert_xml_to_cli(
            request.content,
            board_id,
            yang_tree=request.yang_tree,
        )
        return Xml2CliResponse(cli=cli_lines, errors=errors, board=board_id)

    @app.post("/api/detect-profile", response_model=DetectBoardResponse)
    def api_detect_profile(request: ConvertRequest) -> DetectBoardResponse:
        if request.content.lstrip().startswith("<"):
            board = detect_board_from_xml(request.content)
        else:
            board = detect_board_from_cli(request.content, request.yang_tree)
        return DetectBoardResponse(board=board)

    @app.post("/api/cli2xml", response_model=Cli2XmlResponse)
    def api_cli2xml(request: ConvertRequest) -> Cli2XmlResponse:
        _check_board(request.board)
        if request.board:
            xml_output, errors = convert_cli_to_xml(
                request.content,
                request.board,
                yang_tree=request.yang_tree,
            )
            return Cli2XmlResponse(xml=xml_output, errors=errors, board=request.board)
        xml_output, errors, board = convert_cli_to_xml_auto(
            request.content,
            yang_tree=request.yang_tree,
        )
        return Cli2XmlResponse(xml=xml_output, errors=errors, board=board)

    @app.post("/api/deploy", response_model=DeployResponse)
    def api_deploy(request: DeployRequest) -> DeployResponse:
        _check_board(request.board)
        result = deploy_to_device(
            request.content,
            content_format=request.content_format,
            target=request.target(),
            board=request.board,
            yang_tree=request.yang_tree,
        )
        return DeployResponse(
            success=result.success,
            message=result.message,
            details=list(result.details),
        )

    @app.post("/api/deploy/stream")
    def api_deploy_stream(request: DeployRequest) -> StreamingResponse:
        _check_board(request.board)

        def events():
            for event in deploy_events(
                request.content, content_format=request.content_format,
                target=request.target(), board=request.board, yang_tree=request.yang_tree,
            ):
                yield json.dumps(event, ensure_ascii=False) + "\n"

        return StreamingResponse(
            events(), media_type="application/x-ndjson",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(web_dir / "index.html")

    app.mount("/static", StaticFiles(directory=web_dir), name="static")
    return app
