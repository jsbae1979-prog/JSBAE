import { useEffect, useState } from "react";
import { date, Panel, PlatformIcon, platforms } from "./shared";
import type { Item } from "../contracts";

export default function PublishingHistory({section, embedded = false, refreshKey, onRecords}: {
  section: "drafts" | "published"; embedded?: boolean; refreshKey?: unknown; onRecords?: (rows: Item[]) => void;
}) {
  const [items, setItems] = useState<Item[] | null>(null);
  const [error, setError] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let latest = 0;
    async function read() {
      const request = ++latest;
      try {
        const response = await fetch("/api/studio/modules/publishing?section=" + section, {signal:controller.signal,cache:"no-store"});
        if (!response.ok) throw Error();
        const data = await response.json();
        if (data.section !== section || !Array.isArray(data.items)) throw Error();
        if (!controller.signal.aborted && request === latest) {setItems(data.items); setError(false); onRecords?.(data.items);}
      } catch { if (!controller.signal.aborted && request === latest) setError(true); }
    }
    setItems(null); setError(false); void read();
    function visibleRead() { if (!document.hidden) void read(); }
    if (embedded) window.addEventListener("newsflow:publication-update", visibleRead);
    const timer = embedded ? window.setInterval(visibleRead, 6000) : undefined;
    return () => {controller.abort(); window.clearInterval(timer); window.removeEventListener("newsflow:publication-update",visibleRead);};
  }, [section, attempt, refreshKey, embedded, onRecords]);
  const drafts = section === "drafts";
  const title = drafts ? "게시 초안" : "게시 완료";
  return <div className="management-ui"><Panel title={title} tools={embedded
    ? <button type="button" onClick={() => setAttempt(n => n + 1)}>새로고침</button>
    : <a className="mg-button" href="/studio/publishing">게시 스튜디오</a>}>
    {error ? <p role="alert">목록을 불러오지 못했습니다. <button onClick={() => setAttempt(n => n + 1)}>다시 불러오기</button></p>
      : items === null ? <p role="status">목록을 불러오는 중입니다.</p>
      : items.length === 0 ? <p>{drafts ? "보관된 게시 초안이 없습니다." : "완료한 게시가 없습니다."}</p>
      : <div className="mg-table-scroll"><table><caption>{title} {items.length}건</caption>
          <thead><tr><th>콘텐츠</th><th>플랫폼</th><th>{drafts ? "수정 시간" : "게시 시간"}</th><th>{drafts ? "편집" : "게시 정보"}</th></tr></thead>
          <tbody>{items.map((row, i) => <tr key={row.id ?? i}>
            <td>{!drafts && row.permalink ? <a href={row.permalink} target="_blank" rel="noopener noreferrer">{row.title}</a> : row.title}</td><td><PlatformIcon id={row.platform}/>{platforms.find(p=>p.id===row.platform)?.label ?? row.platform}</td>
            <td>{date(row.at)}</td><td>{drafts
              ? <a href={"/studio/publishing?" + new URLSearchParams({project_id:row.projectId,draft_id:String(row.id)})}>초안 열기</a>
              : <><strong>게시 완료</strong>{row.permalink
                ? <div><a href={row.permalink} target="_blank" rel="noopener noreferrer">{row.platform==="tiktok"?"TikTok":"Instagram"}에서 보기 ↗</a></div>
                : <>{row.account && <div>계정 {row.account}</div>}{row.remoteId && <small>게시 ID {row.remoteId}</small>}</>}</>}</td>
          </tr>)}</tbody></table></div>}
  </Panel></div>;
}
