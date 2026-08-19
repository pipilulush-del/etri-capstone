# OpenAlex 기반 연구 지원 MCP Server

## 실습 목표

MCP Server를 직접 구현하여 LLM이 논문을 찾고 분석·비교하며, 작성한 리포트를 저장하고 다시 활용할 수 있게 한다.

## 요구사항

- OpenAlex를 활용한 논문 검색
- LLM이 식별하고 호출할 수 있는 MCP Tool 제공
- 연구 분야에 맞는 논문 분석 및 비교
- 근거와 출처가 포함된 리포트 작성
- 참고 논문과 리포트 저장, 목록 조회, 불러오기 및 삭제
- SQLite를 사용한 데이터 보존

완성된 결과물은 다음 흐름을 지원해야 한다.

```text
연구 질문
→ OpenAlex를 활용한 논문 검색
→ 연구 목적에 따른 데이터 비교
→ 근거와 출처가 포함된 리포트 작성
→ 리포트 저장
→ 저장된 리포트 목록 조회·불러오기·삭제
```

## 참고 구현

이 저장소에는 Python으로 실행하는 가장 기본적인 MCP Server가 포함되어 있다.

참고 Tool은 입력받은 논문명을 OpenAlex에서 검색하고, 검색된 논문의 제목·발행 연도·저자·DOI·OpenAlex 주소를 반환한다. 이 코드는 MCP Server의 선언, Tool 등록, OpenAlex 요청과 `stdio` 구동 구조를 확인하기 위한 참고 구현이다.

## 준비

Python 3.10 이상이 필요하다.

먼저 Python 버전을 확인한다. 3.10보다 낮다면 설치된 Python 3.10 이상의 실행 명령을 사용한다.

```bash
python3 --version
```

Windows PowerShell:

```powershell
python --version
```

macOS와 Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## MCP Server 실행

```bash
python server.py
```

Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe server.py
```

MCP Host는 위 명령으로 Server를 실행하고 표준 입력과 표준 출력을 통해 통신한다.

## 제공 Tool

```text
search_papers_by_title
get_paper_details
save_report
list_reports
get_report
delete_report
export_report_hwpx
```

`search_papers_by_title`은 입력한 논문명을 OpenAlex에서 검색하고 관련 논문 목록을 반환한다. 제목·발행 연도·저자·DOI·OpenAlex 주소와 함께, 어떤 논문을 더 볼지 고르는 데 필요한 인용 수와 대표 주제를 포함한다. 초록은 포함하지 않는다.

`get_paper_details`는 검색 결과에서 고른 `openalex_id` 목록(최대 10편)을 받아 초록, 주제, 오픈 액세스 여부, 참고문헌 수를 한 번의 요청으로 반환한다. 초록은 OpenAlex가 역색인으로 제공하므로 평문으로 되돌려 전달한다.

`save_report`는 비교·분석한 본문과 출처(`openalex_id`, `note`)를 받아 리포트를 저장한다. 저장 전에 서버가 두 가지를 강제한다. 모든 출처를 OpenAlex에서 한 번에 조회해 실존을 확인하고, 본문의 `[n]` 인용 마커가 `sources` 배열의 번호(1부터 연속)와 정확히 일치하는지 검사한다. 하나라도 어긋나면 아무것도 저장하지 않는다. 출처의 제목·발행 연도·DOI·주소는 클라이언트가 아니라 서버가 OpenAlex 응답에서 채운다.

이미 저장한 리포트를 고칠 때는 같은 Tool에 `report_id`를 함께 넘긴다. 갱신도 신규 저장과 똑같은 검증을 거치므로 검증에 걸리면 기존 리포트는 그대로 남는다. 갱신은 본문과 출처를 전부 새 값으로 교체하며, 최초 저장 시각은 `created_at`에 그대로 두고 갱신 시각을 `updated_at`에 기록한다.

`list_reports`는 저장된 리포트를 본문 없이 최신순으로 나열하고, `get_report`는 `report_id`로 본문과 모든 출처를 인용 번호 순으로 불러오며, `delete_report`는 리포트와 그 출처를 함께 삭제한다.

`export_report_hwpx`는 저장된 리포트를 아래한글 문서로 내보낸다. 제목·연구 질문·본문·출처 목록을 한 문서에 담으며, 본문 Markdown 중 소제목(`##`)·글머리 기호(`-`)·굵은 글씨(`**`)를 한글 서식으로 옮기고 나머지 표기는 글자 그대로 남긴다. `output_dir`을 주면 그 디렉터리에, 생략하면 `server.py` 옆의 `exports`에 저장하고 만들어진 파일의 절대 경로를 반환한다.

## 아래한글 내보내기 형식

내보내는 형식은 HWPX다. HWPX는 ZIP 컨테이너에 OWPML XML을 담는 개방형 표준(KS X 6101)이며 한글 2014 이상이 기본 형식으로 연다. 바이너리 `.hwp`와 달리 표준 라이브러리의 `zipfile`만으로 만들 수 있어 의존성을 추가하지 않는다. `.hwp`가 필요하면 한글에서 연 뒤 다른 이름으로 저장한다.

문서 생성은 `hwpx.py`가 맡는다. 서식 정의(`Contents/header.xml`)와 본문(`Contents/section0.xml`)을 나누어 쓰는 OWPML 구조를 따르며, 리포트에 필요한 문단 모양과 글자 모양만 정의하고 `STYLES`로 이름을 붙여 둔다. `server.py`는 리포트를 문단 목록으로 옮기는 일만 한다.

## 데이터 보존

리포트는 `server.py`와 같은 디렉터리의 `reports.db`(SQLite)에 저장한다. 서버를 실행할 때 파일이 없으면 만들고 스키마를 초기화하므로 별도의 준비 과정은 없다. 이 파일은 `.gitignore`가 제외한다.

내보낸 한글 문서의 기본 위치인 `exports` 디렉터리도 `.gitignore`가 제외한다. 리포트의 원본은 `reports.db`이며 내보낸 문서는 언제든 다시 만들 수 있는 결과물이다.

## OpenAlex API 키

OpenAlex는 API 키를 요구한다. 무료 티어는 하루 $1이며 UTC 자정마다 리셋된다. 검색 요청은 회당 약 $0.001, 단건 조회는 약 $0.0001이므로 실습에는 충분하다. 키 없이 호출하면 공용 예산이 소진된 시점부터 `HTTP 429`가 반환된다.

키는 [openalex.org](https://openalex.org)에서 계정을 만들면 발급된다. 발급받은 키는 저장소 루트의 `.env`에 붙여넣는다.

```text
OPENALEX_API_KEY=발급받은_키
```

`.env`는 `.gitignore`가 제외하므로 커밋되지 않는다. 서버는 시작할 때 이 파일을 읽어 환경변수로 올리며, 이미 환경변수가 설정되어 있으면 그 값을 그대로 쓴다.

## 프로젝트 스킬

저장소를 내려받아 프로젝트 루트에서 LLM 애플리케이션을 실행하면 `.claude/skills`의 스킬을 사용할 수 있다.

```text
/interview 구현할 기능의 요구사항을 명세로 정리
/code-review 현재 변경에서 수정이 필요한 문제만 검토
```
