const { useEffect, useState } = React;

const API_BASE = "/api/reports";
const OPEN_PATH = "/api/open";
const HEADING_PATTERN = /^#{1,6}\s+(.*)$/;
const BULLET_PATTERN = /^\s*[-*]\s+(.*)$/;
const BOLD_DELIMITER = "**";

async function fetchJson(url, options) {
  const response = await fetch(url, options);
  const payload = await response.json();
  if (payload.error) {
    throw new Error(payload.error);
  }
  return payload;
}

/**
 * 출처 주소를 서버에 넘겨 PC의 기본 브라우저로 연다.
 * 페이지를 띄워 둔 창에서 새 창을 열지 않으려는 것이다.
 */
function openInDefaultBrowser(address) {
  fetchJson(OPEN_PATH, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ url: address }),
  }).catch((failure) => window.alert(failure.message));
}

function formatTimestamp(value) {
  return new Date(value).toLocaleString("ko-KR", {
    dateStyle: "medium",
    timeStyle: "short",
  });
}

function writtenAtLabel(report) {
  return report.updated_at
    ? `갱신 ${formatTimestamp(report.updated_at)}`
    : `작성 ${formatTimestamp(report.created_at)}`;
}

/** `**강조**` 표기를 굵은 글씨로 나눈다. 짝이 맞지 않으면 전부 평문으로 둔다. */
function Emphasis({ text }) {
  const segments = text.split(BOLD_DELIMITER);
  if (segments.length % 2 === 0) {
    return text;
  }

  return segments.map((segment, index) =>
    index % 2 === 1 ? <strong key={index}>{segment}</strong> : segment
  );
}

/**
 * 본문 Markdown을 소제목·글머리 기호·굵은 글씨까지만 옮긴다.
 * 아래한글 내보내기와 같은 범위이며, 나머지 표기는 글자 그대로 남는다.
 */
function Markdown({ body }) {
  const lines = body.split("\n").filter((line) => line.trim());

  return (
    <div className="markdown">
      {lines.map((line, index) => {
        const text = line.trim();

        const heading = HEADING_PATTERN.exec(text);
        if (heading) {
          return (
            <h3 key={index}>
              <Emphasis text={heading[1]} />
            </h3>
          );
        }

        const bullet = BULLET_PATTERN.exec(text);
        if (bullet) {
          return (
            <p key={index} className="bullet">
              <Emphasis text={bullet[1]} />
            </p>
          );
        }

        return (
          <p key={index}>
            <Emphasis text={text} />
          </p>
        );
      })}
    </div>
  );
}

function ReportList({ reports, selectedId, onSelect }) {
  if (reports.length === 0) {
    return <p className="empty">저장된 리포트가 없습니다.</p>;
  }

  return (
    <ul className="report-list">
      {reports.map((report) => (
        <li key={report.report_id}>
          <button
            type="button"
            className={report.report_id === selectedId ? "selected" : ""}
            onClick={() => onSelect(report.report_id)}
          >
            <span className="list-title">{report.title}</span>
            <span className="list-question">{report.question}</span>
            <span className="list-meta">
              {writtenAtLabel(report)} · 출처 {report.source_count}편
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

function SourceList({ sources }) {
  return (
    <section className="sources">
      <h3>출처</h3>
      <ul>
        {sources.map((source) => {
          const address = source.doi || source.url;
          return (
            <li key={source.citation_index}>
              <span className="source-title">
                <b>[{source.citation_index}]</b> {source.title}
                {source.publication_year ? ` (${source.publication_year})` : ""}
              </span>
              <span className="source-note">근거 — {source.note}</span>
              {address ? (
                <a
                  href={address}
                  onClick={(event) => {
                    event.preventDefault();
                    openInDefaultBrowser(address);
                  }}
                >
                  {address}
                </a>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function ReportView({ report }) {
  return (
    <article className="report">
      <h2>{report.title}</h2>
      <p className="question">연구 질문 — {report.question}</p>
      <p className="meta">
        {writtenAtLabel(report)} · 출처 {report.source_count}편
      </p>
      <Markdown body={report.body} />
      <SourceList sources={report.sources} />
    </article>
  );
}

function App() {
  const [reports, setReports] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [report, setReport] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    fetchJson(API_BASE)
      .then((payload) => setReports(payload.reports))
      .catch((failure) => setError(failure.message));
  }, []);

  useEffect(() => {
    if (selectedId === null) {
      return;
    }

    setReport(null);
    setError(null);
    fetchJson(`${API_BASE}/${selectedId}`)
      .then(setReport)
      .catch((failure) => setError(failure.message));
  }, [selectedId]);

  function mainPanel() {
    if (error) {
      return <p className="error">{error}</p>;
    }
    if (selectedId === null) {
      return <p className="empty">왼쪽 목록에서 리포트를 선택하세요.</p>;
    }
    if (report === null) {
      return <p className="empty">불러오는 중…</p>;
    }
    return <ReportView report={report} />;
  }

  return (
    <div className="layout">
      <aside>
        <h1>저장된 리포트</h1>
        <p className="count">{reports.length}건</p>
        <ReportList
          reports={reports}
          selectedId={selectedId}
          onSelect={setSelectedId}
        />
      </aside>
      <main>{mainPanel()}</main>
    </div>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(<App />);
