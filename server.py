from __future__ import annotations

import json
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from mcp.server import MCPServer

from hwpx import Paragraph, write_hwpx


OPENALEX_WORKS_URL = "https://api.openalex.org/works"
DEFAULT_RESULT_LIMIT = 5
MAX_RESULT_LIMIT = 10
MAX_DETAIL_IDS = 10

ENV_PATH = Path(__file__).with_name(".env")
DB_PATH = Path(__file__).with_name("reports.db")
EXPORT_DIR = Path(__file__).with_name("exports")
CITATION_MARKER_PATTERN = re.compile(r"\[(\d+)\]")
HEADING_PATTERN = re.compile(r"^#{1,6}\s+(.*)$")
BULLET_PATTERN = re.compile(r"^\s*[-*]\s+(.*)$")
BOLD_DELIMITER = "**"
INVALID_FILENAME_PATTERN = re.compile(r'[\\/:*?"<>|\s]+')
MAX_FILENAME_STEM = 60
SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS reports (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        title      TEXT NOT NULL,
        question   TEXT NOT NULL,
        body       TEXT NOT NULL,
        created_at TEXT NOT NULL,         -- ISO 8601 UTC, 최초 저장 시각
        updated_at TEXT                   -- 갱신 시각. 갱신 전에는 NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS report_sources (
        id               INTEGER PRIMARY KEY AUTOINCREMENT,
        report_id        INTEGER NOT NULL
                         REFERENCES reports(id) ON DELETE CASCADE,
        citation_index   INTEGER NOT NULL, -- 본문 [n] 마커의 n, 1부터 연속
        openalex_id      TEXT NOT NULL,
        note             TEXT NOT NULL,    -- 클라이언트가 제공
        title            TEXT NOT NULL,    -- 이하 서버가 OpenAlex에서 채움
        publication_year INTEGER,
        doi              TEXT,
        url              TEXT,
        UNIQUE (report_id, citation_index)
    )
    """,
)

SUMMARY_FIELDS = (
    "id,display_name,publication_year,doi,authorships,primary_location,"
    "cited_by_count,primary_topic"
)
DETAIL_FIELDS = (
    f"{SUMMARY_FIELDS},type,topics,open_access,referenced_works,"
    "abstract_inverted_index"
)

server = MCPServer(
    name="openalex-paper-search",
    title="OpenAlex 논문 검색",
    description=(
        "논문을 검색하고 상세 정보를 반환하며, 근거와 출처가 포함된 "
        "리포트를 저장하고 다시 활용합니다."
    ),
)


def _author_names(authorships: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for authorship in authorships:
        author = authorship.get("author") or {}
        name = author.get("display_name")
        if name:
            names.append(str(name))
    return names


def _topic_name(topic: dict[str, Any] | None) -> str | None:
    return (topic or {}).get("display_name")


def _abstract_text(inverted_index: dict[str, list[int]] | None) -> str | None:
    """OpenAlex가 역색인으로 제공하는 초록을 원래 순서의 평문으로 되돌린다."""

    if not inverted_index:
        return None

    words_by_position: list[tuple[int, str]] = []
    for word, positions in inverted_index.items():
        for position in positions:
            words_by_position.append((position, word))

    words_by_position.sort()
    return " ".join(word for _, word in words_by_position)


def _fetch_works(params: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """OpenAlex works 엔드포인트를 호출하고 (응답, 오류 메시지)를 반환한다."""

    api_key = os.getenv("OPENALEX_API_KEY")
    if api_key:
        params["api_key"] = api_key

    request = Request(
        f"{OPENALEX_WORKS_URL}?{urlencode(params)}",
        headers={"User-Agent": "etri-capstone/1.0"},
    )

    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response), None
    except HTTPError as error:
        return None, f"OpenAlex가 HTTP {error.code} 응답을 반환했습니다."
    except URLError as error:
        return None, f"OpenAlex에 연결하지 못했습니다: {error.reason}"


def _paper_summary(work: dict[str, Any]) -> dict[str, Any]:
    primary_location = work.get("primary_location") or {}
    return {
        "openalex_id": work.get("id"),
        "title": work.get("display_name"),
        "publication_year": work.get("publication_year"),
        "authors": _author_names(work.get("authorships") or []),
        "doi": work.get("doi"),
        "landing_page_url": primary_location.get("landing_page_url"),
        "cited_by_count": work.get("cited_by_count"),
        "primary_topic": _topic_name(work.get("primary_topic")),
    }


def _paper_detail(work: dict[str, Any]) -> dict[str, Any]:
    open_access = work.get("open_access") or {}
    detail = _paper_summary(work)
    detail.update(
        {
            "type": work.get("type"),
            "topics": [_topic_name(topic) for topic in (work.get("topics") or [])],
            "is_open_access": open_access.get("is_oa"),
            "open_access_url": open_access.get("oa_url"),
            "referenced_works_count": len(work.get("referenced_works") or []),
            "abstract": _abstract_text(work.get("abstract_inverted_index")),
        }
    )
    return detail


@server.tool(structured_output=True)
def search_papers_by_title(
    title: str,
    limit: int = DEFAULT_RESULT_LIMIT,
) -> dict[str, Any]:
    """논문명을 검색어로 사용해 OpenAlex에서 관련 논문을 찾는다.

    초록 같은 상세 정보는 포함하지 않는다. 검색 결과에서 논문을 고른 뒤
    openalex_id를 get_paper_details에 전달해 상세 정보를 받는다.

    Args:
        title: 찾고 싶은 논문의 이름 또는 제목에 포함된 검색어.
        limit: 반환할 논문 수. 기본값은 5이며 최대 10이다.
    """

    normalized_title = title.strip()
    if not normalized_title:
        return {
            "query": title,
            "error": "검색할 논문명을 입력해 주세요.",
            "papers": [],
        }

    safe_limit = max(1, min(limit, MAX_RESULT_LIMIT))
    payload, error = _fetch_works(
        {
            "search": normalized_title,
            "per_page": safe_limit,
            "select": SUMMARY_FIELDS,
        }
    )
    if payload is None:
        return {"query": normalized_title, "error": error, "papers": []}

    papers = [_paper_summary(work) for work in payload.get("results", [])]
    return {
        "query": normalized_title,
        "count": len(papers),
        "papers": papers,
    }


@server.tool(structured_output=True)
def get_paper_details(openalex_ids: list[str]) -> dict[str, Any]:
    """선택한 논문들의 상세 정보를 한 번에 가져온다.

    초록, 인용 수, 주제, 오픈 액세스 여부를 함께 반환하므로 논문을 비교하거나
    리포트의 근거와 출처를 정리할 때 사용한다.

    Args:
        openalex_ids: search_papers_by_title이 반환한 openalex_id 목록. 최대 10개.
    """

    requested_ids = [
        openalex_id.strip() for openalex_id in openalex_ids if openalex_id.strip()
    ]
    if not requested_ids:
        return {
            "error": "상세 정보를 조회할 openalex_id를 입력해 주세요.",
            "papers": [],
        }
    if len(requested_ids) > MAX_DETAIL_IDS:
        return {
            "error": f"한 번에 조회할 수 있는 논문은 최대 {MAX_DETAIL_IDS}편입니다.",
            "papers": [],
        }

    payload, error = _fetch_works(
        {
            "filter": "openalex_id:" + "|".join(requested_ids),
            "per_page": len(requested_ids),
            "select": DETAIL_FIELDS,
        }
    )
    if payload is None:
        return {"requested_ids": requested_ids, "error": error, "papers": []}

    papers = [_paper_detail(work) for work in payload.get("results", [])]
    return {
        "requested_ids": requested_ids,
        "count": len(papers),
        "papers": papers,
    }


def _load_env_file() -> None:
    """.env의 KEY=VALUE를 환경변수로 올린다. 이미 설정된 값은 덮어쓰지 않는다."""

    if not ENV_PATH.exists():
        return

    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


@contextmanager
def _database() -> Iterator[sqlite3.Connection]:
    """리포트 DB 연결을 열고, 블록이 끝나면 커밋 또는 롤백한 뒤 닫는다."""

    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _init_database() -> None:
    """DB 파일이 없으면 만들고 스키마를 초기화한다.

    updated_at 없이 만들어진 기존 DB에는 컬럼을 추가한다. 기존 행은 NULL로 남는다.
    """

    with _database() as connection:
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)

        columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(reports)")
        }
        if "updated_at" not in columns:
            connection.execute("ALTER TABLE reports ADD COLUMN updated_at TEXT")


def _bare_openalex_id(value: str | None) -> str:
    """URL 형태와 W로 시작하는 형태를 같은 값으로 비교할 수 있게 맞춘다."""

    return str(value or "").rstrip("/").rsplit("/", 1)[-1].upper()


def _normalized_sources(
    sources: list[dict[str, Any]],
) -> tuple[list[dict[str, str]] | None, str | None]:
    """출처 목록의 개수와 필수 필드를 확인하고 (정리된 목록, 오류)를 반환한다."""

    if not sources:
        return None, "리포트에는 근거가 될 출처를 최소 1편 포함해야 합니다."
    if len(sources) > MAX_DETAIL_IDS:
        return None, f"한 리포트에 담을 수 있는 출처는 최대 {MAX_DETAIL_IDS}편입니다."

    normalized: list[dict[str, str]] = []
    for position, source in enumerate(sources, start=1):
        openalex_id = str(source.get("openalex_id") or "").strip()
        note = str(source.get("note") or "").strip()
        if not openalex_id:
            return None, f"{position}번째 출처의 openalex_id가 비어 있습니다."
        if not note:
            return None, f"{position}번째 출처의 note가 비어 있습니다."
        normalized.append({"openalex_id": openalex_id, "note": note})

    return normalized, None


def _citation_error(body: str, sources: list[dict[str, str]]) -> str | None:
    """본문의 [n] 마커와 출처 번호가 정확히 대응하지 않으면 그 사유를 반환한다."""

    cited = {int(marker) for marker in CITATION_MARKER_PATTERN.findall(body)}
    expected = set(range(1, len(sources) + 1))

    out_of_range = sorted(cited - expected)
    if out_of_range:
        markers = ", ".join(f"[{number}]" for number in out_of_range)
        return (
            f"본문이 존재하지 않는 출처 {markers}을(를) 인용했습니다. "
            f"사용할 수 있는 인용 번호는 1부터 {len(sources)}까지입니다."
        )

    uncited = sorted(expected - cited)
    if uncited:
        listed = ", ".join(
            f"[{number}] {sources[number - 1]['openalex_id']}" for number in uncited
        )
        return f"본문이 한 번도 인용하지 않은 출처가 있습니다: {listed}"

    return None


def _verified_works(
    sources: list[dict[str, str]],
) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    """모든 출처를 OpenAlex에서 한 번에 조회하고 (id별 논문, 오류)를 반환한다."""

    requested_ids = [source["openalex_id"] for source in sources]
    payload, error = _fetch_works(
        {
            "filter": "openalex_id:" + "|".join(requested_ids),
            "per_page": len(requested_ids),
            "select": SUMMARY_FIELDS,
        }
    )
    if payload is None:
        return None, f"출처 검증을 마치지 못해 리포트를 저장하지 않았습니다. {error}"

    works = {
        _bare_openalex_id(work.get("id")): work for work in payload.get("results", [])
    }
    unverified = [
        source["openalex_id"]
        for source in sources
        if _bare_openalex_id(source["openalex_id"]) not in works
    ]
    if unverified:
        return None, (
            "OpenAlex에서 확인되지 않은 openalex_id가 있어 저장하지 않았습니다: "
            + ", ".join(unverified)
        )

    return works, None


def _source_row(
    report_id: int,
    citation_index: int,
    source: dict[str, str],
    work: dict[str, Any],
) -> tuple[Any, ...]:
    """저장 시점의 서지 정보를 OpenAlex 응답에서 채워 report_sources 행을 만든다."""

    primary_location = work.get("primary_location") or {}
    return (
        report_id,
        citation_index,
        work.get("id"),
        source["note"],
        work.get("display_name"),
        work.get("publication_year"),
        work.get("doi"),
        primary_location.get("landing_page_url"),
    )


@server.tool(structured_output=True)
def save_report(
    title: str,
    question: str,
    body: str,
    sources: list[dict[str, Any]],
    report_id: int | None = None,
) -> dict[str, Any]:
    """비교·분석한 결과를 근거와 출처가 포함된 리포트로 저장하거나 갱신한다.

    저장 전에 서버가 모든 출처를 OpenAlex에서 조회해 실존을 확인하고, 본문의
    [n] 마커와 sources의 대응을 검사한다. 하나라도 어긋나면 저장하지 않는다.
    출처의 제목·발행 연도·DOI·주소는 서버가 OpenAlex 응답에서 채운다.

    Args:
        title: 리포트 제목.
        question: 이 리포트가 답하는 연구 질문.
        body: 비교·분석 서술. Markdown 자유 형식이며, 출처는 [1] [2] 형태의
            마커로 인용한다. sources의 모든 항목을 최소 한 번 인용해야 하고,
            sources에 없는 번호를 인용하면 저장이 거부된다. 한 지점에서 여러
            출처를 인용할 때는 [1][2]처럼 이어 쓴다.
        sources: 근거 논문 목록. 1편 이상 10편 이하이며 배열 순서가 곧 인용
            번호다. 각 항목은 get_paper_details가 반환한 openalex_id와, 그
            논문이 리포트의 어느 근거인지 한 줄로 적은 note를 포함한다.
        report_id: 생략하면 새 리포트를 저장한다. 기존 리포트를 고칠 때만 그
            식별자를 넘기며, 이때 title·question·body·sources가 모두 새 값으로
            교체된다. 일부만 고칠 수는 없으므로 바꾸지 않을 항목도 그대로 다시
            넘겨야 한다. 검증에 걸리면 기존 리포트는 그대로 남는다.
    """

    normalized_title = title.strip()
    normalized_question = question.strip()
    normalized_body = body.strip()

    empty_fields = [
        name
        for name, value in (
            ("title", normalized_title),
            ("question", normalized_question),
            ("body", normalized_body),
        )
        if not value
    ]
    if empty_fields:
        return {"error": f"다음 항목이 비어 있습니다: {', '.join(empty_fields)}."}

    normalized_sources, source_error = _normalized_sources(sources)
    if normalized_sources is None:
        return {"error": source_error}

    citation_error = _citation_error(normalized_body, normalized_sources)
    if citation_error:
        return {"error": citation_error}

    works, verification_error = _verified_works(normalized_sources)
    if works is None:
        return {"error": verification_error}

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with _database() as connection:
            if report_id is None:
                cursor = connection.execute(
                    "INSERT INTO reports (title, question, body, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (
                        normalized_title,
                        normalized_question,
                        normalized_body,
                        timestamp,
                    ),
                )
                stored_id = int(cursor.lastrowid)
                created_at, updated_at = timestamp, None
            else:
                existing = connection.execute(
                    "SELECT created_at FROM reports WHERE id = ?", (report_id,)
                ).fetchone()
                if existing is None:
                    return {
                        "error": (
                            f"report_id {report_id}에 해당하는 리포트를 찾을 수 없어"
                            " 갱신하지 않았습니다."
                        )
                    }

                connection.execute(
                    "UPDATE reports SET title = ?, question = ?, body = ?,"
                    " updated_at = ? WHERE id = ?",
                    (
                        normalized_title,
                        normalized_question,
                        normalized_body,
                        timestamp,
                        report_id,
                    ),
                )
                connection.execute(
                    "DELETE FROM report_sources WHERE report_id = ?", (report_id,)
                )
                stored_id = report_id
                created_at, updated_at = existing["created_at"], timestamp

            connection.executemany(
                "INSERT INTO report_sources (report_id, citation_index, openalex_id,"
                " note, title, publication_year, doi, url)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    _source_row(
                        stored_id,
                        citation_index,
                        source,
                        works[_bare_openalex_id(source["openalex_id"])],
                    )
                    for citation_index, source in enumerate(normalized_sources, start=1)
                ],
            )
    except sqlite3.Error as error:
        return {"error": f"리포트를 저장하지 못했습니다: {error}"}

    return {
        "report_id": stored_id,
        "title": normalized_title,
        "source_count": len(normalized_sources),
        "created_at": created_at,
        "updated_at": updated_at,
    }


@server.tool(structured_output=True)
def list_reports() -> dict[str, Any]:
    """저장된 리포트를 최신순으로 나열한다.

    본문은 포함하지 않는다. 본문과 출처가 필요하면 report_id를 get_report에
    전달한다.
    """

    try:
        with _database() as connection:
            rows = connection.execute(
                "SELECT reports.id, reports.title, reports.question,"
                " reports.created_at, reports.updated_at,"
                " (SELECT COUNT(*) FROM report_sources"
                "  WHERE report_sources.report_id = reports.id) AS source_count"
                " FROM reports"
                " ORDER BY reports.created_at DESC, reports.id DESC"
            ).fetchall()
    except sqlite3.Error as error:
        return {"error": f"리포트 목록을 조회하지 못했습니다: {error}", "reports": []}

    reports = [
        {
            "report_id": row["id"],
            "title": row["title"],
            "question": row["question"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "source_count": row["source_count"],
        }
        for row in rows
    ]
    return {"count": len(reports), "reports": reports}


def _load_report(report_id: int) -> tuple[dict[str, Any] | None, str | None]:
    """리포트 본문과 출처를 인용 번호 순으로 읽어 (리포트, 오류)를 반환한다."""

    try:
        with _database() as connection:
            report = connection.execute(
                "SELECT id, title, question, body, created_at, updated_at"
                " FROM reports WHERE id = ?",
                (report_id,),
            ).fetchone()
            if report is None:
                return None, (
                    f"report_id {report_id}에 해당하는 리포트를 찾을 수 없습니다."
                )

            source_rows = connection.execute(
                "SELECT citation_index, openalex_id, title, note, publication_year,"
                " doi, url"
                " FROM report_sources WHERE report_id = ? ORDER BY citation_index",
                (report_id,),
            ).fetchall()
    except sqlite3.Error as error:
        return None, f"리포트를 조회하지 못했습니다: {error}"

    sources = [dict(row) for row in source_rows]
    return {
        "report_id": report["id"],
        "title": report["title"],
        "question": report["question"],
        "body": report["body"],
        "created_at": report["created_at"],
        "updated_at": report["updated_at"],
        "source_count": len(sources),
        "sources": sources,
    }, None


@server.tool(structured_output=True)
def get_report(report_id: int) -> dict[str, Any]:
    """저장된 리포트의 본문과 모든 출처를 불러온다.

    출처는 citation_index 오름차순으로 반환하며, 이 번호가 본문의 [n] 마커와
    1:1로 대응한다.

    Args:
        report_id: list_reports 또는 save_report가 반환한 리포트 식별자.
    """

    report, error = _load_report(report_id)
    if report is None:
        return {"error": error}

    return report


@server.tool(structured_output=True)
def delete_report(report_id: int) -> dict[str, Any]:
    """저장된 리포트를 출처와 함께 삭제한다.

    Args:
        report_id: 삭제할 리포트의 식별자.
    """

    try:
        with _database() as connection:
            cursor = connection.execute(
                "DELETE FROM reports WHERE id = ?", (report_id,)
            )
            deleted = cursor.rowcount > 0
    except sqlite3.Error as error:
        return {"error": f"리포트를 삭제하지 못했습니다: {error}"}

    if not deleted:
        return {"error": f"report_id {report_id}에 해당하는 리포트를 찾을 수 없습니다."}

    return {"report_id": report_id, "deleted": True}


def _emphasis_runs(text: str) -> list[tuple[str, bool]]:
    """`**강조**` 표기를 굵은 런으로 나눈다. 짝이 맞지 않으면 전부 평문으로 둔다."""

    segments = text.split(BOLD_DELIMITER)
    if len(segments) % 2 == 0:
        return [(text, False)]

    return [
        (segment, index % 2 == 1)
        for index, segment in enumerate(segments)
        if segment
    ]


def _body_paragraphs(body: str) -> list[Paragraph]:
    """본문 Markdown을 문단 목록으로 옮긴다.

    소제목·글머리 기호·굵은 글씨만 서식으로 옮기고 나머지 표기는 글자 그대로
    남는다. 문단 사이 간격은 문단 모양이 주므로 빈 줄은 버린다.
    """

    paragraphs: list[Paragraph] = []
    for line in body.splitlines():
        text = line.strip()
        if not text:
            continue

        heading = HEADING_PATTERN.match(text)
        if heading:
            paragraphs.append(("heading", _emphasis_runs(heading.group(1))))
            continue

        bullet = BULLET_PATTERN.match(text)
        if bullet:
            paragraphs.append(
                ("bullet", [("· ", False), *_emphasis_runs(bullet.group(1))])
            )
            continue

        paragraphs.append(("body", _emphasis_runs(text)))

    return paragraphs


def _source_paragraphs(sources: list[dict[str, Any]]) -> list[Paragraph]:
    """출처 목록을 인용 번호·서지·근거·주소 순서의 문단으로 만든다."""

    paragraphs: list[Paragraph] = [("heading", [("출처", False)])]
    for source in sources:
        year = source["publication_year"]
        described = source["title"] + (f" ({year})" if year else "")
        paragraphs.append(
            ("source", [(f"[{source['citation_index']}] ", True), (described, False)])
        )
        paragraphs.append(("source_detail", [(f"근거 — {source['note']}", False)]))

        address = source["doi"] or source["url"]
        if address:
            paragraphs.append(("source_detail", [(address, False)]))

    return paragraphs


def _report_paragraphs(report: dict[str, Any]) -> list[Paragraph]:
    written_at = report["updated_at"] or report["created_at"]
    label = "갱신" if report["updated_at"] else "작성"
    summary = f"{label} {written_at} · 출처 {report['source_count']}편"
    return [
        ("title", [(report["title"], False)]),
        ("meta", [(f"연구 질문 — {report['question']}", False)]),
        ("meta", [(summary, False)]),
        *_body_paragraphs(report["body"]),
        *_source_paragraphs(report["sources"]),
    ]


def _export_filename(report_id: int, title: str) -> str:
    """제목을 파일명에 쓸 수 있게 다듬는다. 남는 글자가 없으면 번호만 쓴다."""

    stem = INVALID_FILENAME_PATTERN.sub("_", title).strip("_. ")[:MAX_FILENAME_STEM]
    return f"report-{report_id}-{stem}.hwpx" if stem else f"report-{report_id}.hwpx"


@server.tool(structured_output=True)
def export_report_hwpx(report_id: int, output_dir: str | None = None) -> dict[str, Any]:
    """저장된 리포트를 아래한글 문서(.hwpx)로 내보낸다.

    제목·연구 질문·본문·출처 목록을 한 문서에 담는다. HWPX는 한글 2014 이상이
    기본으로 여는 개방형 표준 형식이다.

    Args:
        report_id: 내보낼 리포트의 식별자.
        output_dir: 저장할 디렉터리. 생략하면 server.py 옆의 exports에 저장한다.
            없으면 만든다.
    """

    report, load_error = _load_report(report_id)
    if report is None:
        return {"error": load_error}

    directory = Path(output_dir).expanduser() if output_dir else EXPORT_DIR
    file_path = directory / _export_filename(report_id, report["title"])
    try:
        directory.mkdir(parents=True, exist_ok=True)
        write_hwpx(file_path, report["title"], _report_paragraphs(report))
    except OSError as error:
        return {"error": f"한글 문서를 저장하지 못했습니다: {error}"}

    return {
        "report_id": report_id,
        "title": report["title"],
        "file_path": str(file_path.resolve()),
        "source_count": report["source_count"],
    }


if __name__ == "__main__":
    _load_env_file()
    _init_database()
    server.run(transport="stdio")
