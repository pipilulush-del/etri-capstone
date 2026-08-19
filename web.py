from __future__ import annotations

import json
import webbrowser
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from server import _database, _init_database, get_report, list_reports


WEB_DIR = Path(__file__).with_name("web")
WEB_HOST = "127.0.0.1"
WEB_PORT = 3000
API_PREFIX = "/api/reports"
OPEN_PATH = "/api/open"


def _is_stored_address(url: str) -> bool:
    """저장된 출처의 DOI 또는 주소인지 확인한다."""

    if not url:
        return False

    with _database() as connection:
        found = connection.execute(
            "SELECT 1 FROM report_sources WHERE doi = ? OR url = ? LIMIT 1",
            (url, url),
        ).fetchone()

    return found is not None


class ReportViewerHandler(SimpleHTTPRequestHandler):
    """web 디렉터리의 React 페이지와 리포트 조회 API를 한 포트에서 제공한다.

    조회 결과는 MCP Tool인 list_reports·get_report를 그대로 호출해 얻는다.
    저장·갱신·삭제는 MCP Server가 맡고, 이 서버는 읽기만 한다.

    출처 주소는 페이지가 직접 열지 않고 이 서버가 기본 브라우저로 연다.
    페이지를 앱 안에 띄워 둔 채로 논문을 밖에서 볼 수 있게 하기 위해서다.
    """

    extensions_map = {**SimpleHTTPRequestHandler.extensions_map, ".jsx": "text/babel"}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == API_PREFIX or path.startswith(f"{API_PREFIX}/"):
            self._send_json(*self._api_response(path))
            return

        super().do_GET()

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == OPEN_PATH:
            self._send_json(*self._open_response())
            return

        self._send_json(
            HTTPStatus.NOT_FOUND, {"error": f"알 수 없는 경로입니다: {path}"}
        )

    def _api_response(self, path: str) -> tuple[HTTPStatus, dict[str, Any]]:
        """API 경로를 (상태 코드, 반환 payload)로 옮긴다."""

        remainder = path[len(API_PREFIX) :].strip("/")
        if not remainder:
            return HTTPStatus.OK, list_reports()
        if not remainder.isdigit():
            return HTTPStatus.NOT_FOUND, {"error": f"알 수 없는 경로입니다: {path}"}

        payload = get_report(int(remainder))
        if "error" in payload:
            return HTTPStatus.NOT_FOUND, payload

        return HTTPStatus.OK, payload

    def _open_response(self) -> tuple[HTTPStatus, dict[str, Any]]:
        """요청받은 주소를 기본 브라우저로 연다. 저장된 출처의 주소만 연다."""

        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return HTTPStatus.BAD_REQUEST, {"error": "요청 본문을 읽지 못했습니다."}

        url = str(payload.get("url") or "").strip()
        if not _is_stored_address(url):
            return HTTPStatus.NOT_FOUND, {
                "error": "저장된 출처의 주소가 아니어서 열지 않았습니다."
            }

        if not webbrowser.open(url):
            return HTTPStatus.INTERNAL_SERVER_ERROR, {
                "error": "기본 브라우저를 열지 못했습니다."
            }

        return HTTPStatus.OK, {"opened": True, "url": url}

    def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    _init_database()
    with ThreadingHTTPServer((WEB_HOST, WEB_PORT), ReportViewerHandler) as httpd:
        print(f"리포트 뷰어: http://{WEB_HOST}:{WEB_PORT}")
        httpd.serve_forever()
