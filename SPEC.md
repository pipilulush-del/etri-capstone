# 리포트 저장·재활용 기능 명세

## Context

`etri-capstone`은 OpenAlex를 활용한 연구 지원 MCP Server 실습 저장소다. 현재 `server.py`에는 참고 구현으로 두 개의 Tool이 있다.

- `search_papers_by_title` — 논문명 검색, 요약 목록 반환 (초록 없음)
- `get_paper_details` — `openalex_id` 최대 10개의 상세 정보(초록·주제·오픈 액세스·참고문헌 수) 반환

전송 방식은 `stdio`이며 `.mcp.json`으로 Host에 연결된다. 의존성은 `mcp==2.0.0` 하나이고, OpenAlex 호출은 표준 라이브러리 `urllib`로 수행한다. 영속 저장 계층은 아직 없다.

## Goal

LLM이 검색·비교한 결과를 근거와 출처가 포함된 리포트로 저장하고, 이후 세션에서 목록 조회·불러오기·갱신·삭제로 재활용할 수 있게 한다. 저장은 SQLite로 영속화한다.

분석·비교·서술은 LLM이 수행한다. 서버는 데이터를 제공하고, 근거가 부실한 리포트가 저장되지 않도록 구조로 강제한다. 강제 지점은 두 가지다.

1. **출처 실존** — 저장 시점에 OpenAlex로 각 출처를 검증한다. 존재하지 않는 논문이 출처로 저장되는 경로를 남기지 않는다.
2. **본문·출처 구조 정합성** — 본문이 인용한 출처와 `sources` 배열이 정확히 대응해야 저장된다.

## Non-goals

- 리포트 부분 수정 — 갱신은 `title`·`question`·`body`·`sources` 전체를 새 값으로 교체한다. 본문만 또는 출처만 고치는 경로는 두지 않는다
- 갱신 이력 보존 — 이전 내용은 남기지 않고 덮어쓴다
- 갱신 전용 Tool(`update_report`) — 검증 규칙이 두 벌로 갈라지는 것을 막기 위해 `save_report` 하나에 저장 경로를 모은다
- 논문 독립 보관함(`papers` 테이블, `save_papers` 등)
- 리포트 키워드 검색, 페이지네이션
- 의미적 정합성 검증 — 본문의 서술이 해당 논문의 실제 내용과 맞는지는 서버가 판정하지 않는다. 서버가 강제하는 것은 구조적 대응 관계까지다
- 인증, 다중 사용자, 동시 쓰기 제어
- OpenAlex 응답 캐싱 — 상세 조회와 출처 검증은 매번 API 호출
- 저장된 출처 메타데이터의 사후 갱신
- 자동 테스트 작성

## User flow

```text
연구 질문
→ search_papers_by_title 로 후보 논문 탐색
→ get_paper_details 로 선택 논문의 초록·주제·인용수 확보
→ LLM이 연구 목적에 따라 비교·분석하고 리포트 본문 작성
   (본문에서 출처를 [1] [2] 마커로 인용)
→ save_report 로 본문 + 출처(openalex_id, note) 저장
   (서버가 OpenAlex로 실존을 검증하고, 마커와 출처의 대응을 검사한 뒤 서지 정보를 채운다)
→ 이후 list_reports → get_report
→ (필요 시) save_report 에 report_id 를 얹어 갱신, delete_report 로 삭제
```

## Functional requirements

### 저장 계층

1. 서버 시작 시 SQLite 파일이 없으면 생성하고 스키마를 초기화한다(`CREATE TABLE IF NOT EXISTS`).
2. DB 파일은 `server.py`와 같은 디렉터리의 `reports.db`로 고정한다. `.gitignore`가 `*.db`를 이미 제외한다.
3. 저장은 리포트와 출처를 한 트랜잭션으로 처리한다. 검증 중 하나라도 실패하면 아무것도 저장하지 않는다.

### 입력 검증

4. `save_report`는 `title`, `question`, `body`, `sources`를 모두 요구한다. 하나라도 비면 저장하지 않고 오류를 반환한다.
5. `sources`는 최소 1개, 최대 10개다. 상한은 기존 `MAX_DETAIL_IDS`와 같은 값을 쓴다.
6. 각 출처는 `openalex_id`와 `note`만 받는다. 제목·발행 연도·DOI·URL은 클라이언트에게 받지 않는다.

### 출처 실존 검증

7. `save_report`는 저장 전에 모든 `openalex_id`를 OpenAlex에 한 번의 요청으로 조회한다. 기존 `_fetch_works`와 `filter=openalex_id:A|B|C` 방식을 재사용한다.
8. 요청한 `openalex_id` 중 하나라도 조회되지 않으면 리포트를 저장하지 않고, 확인되지 않은 id를 오류에 명시한다.
9. OpenAlex 호출 자체가 실패하면 리포트를 저장하지 않는다. 검증 없이 저장하는 경로를 두지 않는다.
10. 저장되는 출처의 제목·발행 연도·DOI·URL은 서버가 OpenAlex 응답에서 채운다. 이 값들은 저장 시점의 스냅샷이며 이후 갱신하지 않는다.

### 본문·출처 정합성 검증

11. 출처의 인용 번호는 `sources` 배열의 순서다. 첫 항목이 `[1]`, 두 번째가 `[2]`이며 1부터 연속한다.
12. 본문은 출처를 `[n]` 형태의 마커로 인용한다. 서버는 본문에서 `[숫자]` 패턴을 모두 추출해 번호 집합을 만든다.
13. 본문에서 추출한 번호 집합과 `1..len(sources)`가 **정확히 일치**해야 저장한다. 다음 두 경우를 모두 거부한다.
    - 본문이 `sources` 범위 밖 번호를 인용한 경우 — 존재하지 않는 출처를 인용한 것이다
    - `sources`에 있으나 본문이 한 번도 인용하지 않은 번호가 있는 경우 — 본문과 무관한 출처가 딸려온 것이다
14. 같은 번호를 본문에서 여러 번 인용하는 것은 허용한다. 여러 출처를 한 지점에서 인용할 때는 `[1][2]`처럼 마커를 이어 쓴다. `[1,2]` 형태는 지원하지 않는다.

### 조회와 삭제

15. `list_reports`는 본문을 제외한 목록을 최신순으로 반환한다.
16. `get_report`는 본문과 모든 출처를 인용 번호 순으로 반환한다. 각 출처에 인용 번호를 포함해 본문의 마커와 대응시킬 수 있게 한다.
17. `delete_report`는 리포트와 그 출처를 함께 삭제한다.
18. 기존 두 Tool의 동작·반환 형태는 변경하지 않는다.

### 갱신

19. `save_report`는 선택 인자 `report_id`를 받는다. 없으면 새 리포트를 저장하고, 있으면 그 리포트를 갱신한다.
20. 갱신은 `title`·`question`·`body`·`sources`를 모두 새 값으로 교체한다. 부분 수정은 지원하지 않는다.
21. 갱신에도 신규 저장과 **같은 검증을 같은 순서로** 적용한다. 출처 실존과 본문·출처 정합성 중 하나라도 어긋나면 기존 리포트를 그대로 두고 아무것도 바꾸지 않는다.
22. `report_id`에 해당하는 리포트가 없으면 오류를 반환한다. 그 id로 새로 만들지 않는다.
23. 갱신은 본문 수정과 기존 출처의 삭제·재삽입을 한 트랜잭션으로 처리한다. 인용 번호는 새 `sources` 순서로 다시 부여한다.
24. `created_at`은 최초 저장 시각을 유지하고, 갱신 시각은 `updated_at`에 기록한다. 한 번도 갱신되지 않은 리포트의 `updated_at`은 `null`이다.
25. `list_reports`의 정렬은 `created_at` 내림차순을 유지한다. 갱신은 목록 순서를 바꾸지 않는다.

## Tool contracts

기존 코드 관례를 따른다 — `@server.tool(structured_output=True)`, dict 반환, 한국어 docstring과 `Args`, 예외를 던지지 않고 `{"error": ...}` 반환.

최종 Tool은 6개다.

```text
search_papers_by_title   (기존)
get_paper_details        (기존)
save_report              (신규)
list_reports             (신규)
get_report               (신규)
delete_report            (신규)
```

### `save_report(title, question, body, sources, report_id=None) -> dict`

| 인자 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `title` | `str` | 필수 | 리포트 제목 |
| `question` | `str` | 필수 | 이 리포트가 답하는 연구 질문 |
| `body` | `str` | 필수 | 비교·분석 서술. Markdown 자유 형식. 출처는 `[n]` 마커로 인용하며, `sources`의 모든 항목이 최소 한 번 인용되어야 한다 |
| `sources` | `list[dict]` | 필수 | 1개 이상 10개 이하. **배열 순서가 곧 인용 번호다** |
| `report_id` | `int` | 선택 | 지정하면 그 리포트를 갱신한다. 생략하면 새 리포트를 저장한다 |

`sources[]` 항목은 두 필드만 받는다.

| 필드 | 타입 | 필수 | 설명 |
|---|---|---|---|
| `openalex_id` | `str` | 필수 | `get_paper_details`가 반환한 id. 서버가 OpenAlex에서 실존을 확인한다 |
| `note` | `str` | 필수 | 이 논문이 리포트의 어느 근거인지 한 줄 |

제목·발행 연도·DOI·URL은 서버가 OpenAlex 응답에서 채운다. 클라이언트가 보낸 값이 있어도 사용하지 않는다.

성공 반환:

```json
{ "report_id": 1, "title": "...", "source_count": 3,
  "created_at": "2026-08-19T10:41:00Z", "updated_at": null }
```

갱신이면 `created_at`은 최초 저장 시각 그대로이고 `updated_at`에 갱신 시각이 담긴다.

### `list_reports() -> dict`

```json
{ "count": 2,
  "reports": [
    { "report_id": 2, "title": "...", "question": "...",
      "created_at": "...", "updated_at": null, "source_count": 4 }
  ] }
```

`created_at` 내림차순. 없으면 `count: 0`과 빈 배열.

### `get_report(report_id: int) -> dict`

`sources`는 `citation_index` 오름차순이며, 본문의 `[n]` 마커와 1:1로 대응한다.

```json
{ "report_id": 1, "title": "...", "question": "...", "body": "...",
  "created_at": "...", "updated_at": "...", "source_count": 3,
  "sources": [ { "citation_index": 1, "openalex_id": "...", "title": "...",
                 "note": "...", "publication_year": 2023,
                 "doi": "...", "url": "..." } ] }
```

### `delete_report(report_id: int) -> dict`

```json
{ "report_id": 1, "deleted": true }
```

## Persistence requirements

```sql
CREATE TABLE IF NOT EXISTS reports (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT NOT NULL,
    question   TEXT NOT NULL,
    body       TEXT NOT NULL,
    created_at TEXT NOT NULL,         -- ISO 8601 UTC, 최초 저장 시각
    updated_at TEXT                   -- 갱신 시각. 갱신 전에는 NULL
);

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
);
```

- 연결마다 `PRAGMA foreign_keys = ON`을 설정한다. SQLite는 기본값이 꺼져 있어 이것이 없으면 CASCADE가 동작하지 않는다.
- 이미 만들어진 `reports.db`에는 `updated_at`이 없다. 시작 시 컬럼 존재를 확인하고 없으면 `ALTER TABLE`로 추가한다. 기존 행의 값은 `NULL`로 남는다.
- 제목 중복을 허용한다. 식별은 `report_id`로만 한다.
- `UNIQUE (report_id, citation_index)`가 인용 번호 중복을 스키마 수준에서 막는다.

## Error behavior

예외를 밖으로 던지지 않고 `{"error": "<한국어 메시지>"}` 형태로 반환한다. 아래 모든 경우에 리포트는 저장되지 않는다.

| 상황 | 반환 |
|---|---|
| `title`/`question`/`body`가 공백 | 어떤 항목이 비었는지 명시 |
| `sources`가 빈 배열 | 근거가 될 출처를 최소 1편 포함해야 한다 |
| `sources`가 10개 초과 | 한 리포트에 담을 수 있는 출처 상한을 명시 |
| 출처에 `openalex_id` 또는 `note` 누락 | 몇 번째 출처의 어떤 필드가 비었는지 명시 |
| OpenAlex에서 확인되지 않은 `openalex_id` | 확인되지 않은 id를 모두 나열한다 |
| OpenAlex 호출 실패 | 검증을 마치지 못해 저장하지 않았음을 명시 |
| 본문이 `sources` 범위 밖 번호를 인용 | 범위 밖 마커 번호와 유효 범위를 명시 |
| 본문이 인용하지 않은 출처가 있음 | 인용되지 않은 번호와 해당 출처의 `openalex_id`를 명시 |
| `get_report`/`delete_report`의 `report_id` 없음 | 해당 id의 리포트를 찾을 수 없다 |
| 갱신 대상 `report_id`가 없음 | 해당 id의 리포트를 찾을 수 없다. 새로 만들지 않는다 |
| SQLite 오류 | 저장 또는 조회 실패 사유 |

## Completion criteria

MCP Host에서 서버를 실행해 다음을 순서대로 확인한다.

1. 서버 최초 실행 후 `reports.db`가 생성되고 두 테이블이 존재한다.
2. Host의 Tool 목록에 6개 Tool이 모두 노출된다.
3. 연구 질문 → `search_papers_by_title` → `get_paper_details` → `save_report`가 이어지고 `report_id`가 반환된다.
4. `sources`를 뺀 `save_report` 호출이 저장 없이 오류를 반환한다.
5. 존재하지 않는 `openalex_id`를 섞은 호출이 저장 없이 거부되고, 해당 id가 오류에 나열된다.
6. 출처 3편 중 본문이 `[1] [2]`만 인용한 호출이 저장 없이 거부되고, 인용되지 않은 3번이 오류에 나열된다.
7. 출처 2편인데 본문이 `[3]`을 인용한 호출이 저장 없이 거부된다.
8. 위 4~7의 실패 후 `list_reports`에 새 리포트가 생기지 않았음을 확인한다.
9. `list_reports`에 정상 저장한 리포트가 최신순 첫 항목으로 보인다.
10. `get_report`가 본문과 출처를 온전히 반환하고, 각 출처의 제목·연도·DOI가 OpenAlex의 실제 값과 일치하며, `citation_index`가 본문 마커와 대응한다.
11. `delete_report` 후 `list_reports`에서 사라지고 해당 `report_sources` 행도 남지 않는다.
12. 서버를 재시작해도 저장된 리포트가 유지된다.
13. 저장된 리포트를 `report_id`와 함께 다시 `save_report`로 호출하면 같은 id로 내용이 교체되고 `list_reports`의 건수가 늘지 않는다.
14. 갱신 호출이 검증에 걸리면 기존 리포트의 본문과 출처가 그대로 남아 있다.
15. 없는 `report_id`로 갱신하면 오류가 반환되고 새 리포트가 만들어지지 않는다.
16. 갱신 후 `get_report`의 `created_at`은 최초 저장 시각이고 `updated_at`이 채워져 있으며, 출처가 새 `sources` 순서로 다시 매겨져 있다.

## Constraints

- Python 3.10 이상
- 의존성 추가 없음 — `sqlite3`와 `re`는 표준 라이브러리
- 기존 파일 구조 유지. 새 Tool은 `server.py`에 추가
- 기존 관례 재사용: 모듈 상단 상수, `_` 접두 헬퍼, 한국어 docstring, dict 반환. 출처 검증은 `_fetch_works`를 재사용한다
- 본문에서 `[숫자]` 표기는 인용 마커로만 사용한다. 각주·참조 링크 등 다른 용도로 쓰지 않는다
- 비밀정보·개인정보 저장 금지

## Assumptions

- 단일 사용자·단일 프로세스 실습 환경이므로 동시 쓰기를 고려하지 않는다
- `created_at`은 서버가 UTC로 기록한다. 클라이언트가 지정하지 않는다
- 저장된 출처 서지 정보는 저장 시점 OpenAlex 값의 스냅샷이다. 이후 OpenAlex에서 값이 바뀌어도 갱신하지 않는다
- 리포트 본문 길이 상한을 두지 않는다
- 인용 마커 추출은 단순 정규식(`\[(\d+)\]`)으로 수행한다. 마크다운 구문을 해석하지 않는다

## Open risks

- **저장이 네트워크에 의존한다.** OpenAlex가 응답하지 않으면 본문을 다 써 놓고도 리포트를 저장할 수 없다. 출처 무결성을 가용성과 맞바꾼 선택이며, 검증을 건너뛰는 우회 경로는 두지 않는다.
- **마커 오탐.** 정규식이 마크다운을 해석하지 않으므로, 본문 코드블록에 `arr[0]`이나 `list[2]` 같은 표기가 있으면 인용 마커로 오인되어 저장이 거부될 수 있다. 회피 방법은 본문에서 대괄호 숫자 표기를 인용 외 용도로 쓰지 않는 것이다.
- **`note`의 실질.** 필수 필드로 강제할 수 있는 것은 비어 있지 않음까지다. 내용이 실제 근거인지는 프롬프트 품질에 달려 있다.
- **갱신은 전체 교체다.** 오타 하나를 고치려 해도 본문과 출처를 모두 다시 보내야 한다. 부분 수정을 지원하면 인용 마커와 출처 배열의 대응을 검사할 기준이 흔들리므로, 검증을 온전히 유지하는 쪽을 택했다.
- **덮어쓰기는 되돌릴 수 없다.** 갱신하면 이전 본문은 남지 않는다. 단일 사용자 실습 환경을 전제한 선택이다.
- **의미적 정합성.** 출처는 모두 실존하고 본문과 1:1로 대응하지만, `[2]`가 붙은 문장의 주장이 2번 논문의 실제 내용과 맞는지는 서버가 판정할 수 없다. 비목표로 확정되었으며, 이 층위의 검증은 LLM 또는 검토자의 몫이다.
