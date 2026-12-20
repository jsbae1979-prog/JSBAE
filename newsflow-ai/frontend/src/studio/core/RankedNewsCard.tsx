import type { Item } from "../contracts";
import { NewsImage } from "./shared";
import "./ranked-news-card.css";

export default function RankedNewsCard({ item, selected, onSelect }: {
  item: Item; selected: boolean; onSelect: (rank: number) => void;
}) {
  const references = (item.references ?? []).filter((ref: Item) => /^https?:\/\//i.test(ref?.url ?? ""));
  return (
    <div className="ranked-news-item">
      <button type="button" className={`core-news-card ${selected ? "selected" : ""}`}
        onClick={() => onSelect(item.rank)} aria-pressed={selected}>
        <div className="core-news-picture"><NewsImage item={item} /><b>TOP {item.rank}</b></div>
        <div>
          <small>{item.category || "분석 뉴스"}</small>
          <strong>{item.title}</strong>
          <p>{item.summary}</p>
        </div>
      </button>
      {references.length > 0 && <div className="ranked-news-links">
        {references.map((ref: Item) => (
          <a key={ref.url} href={ref.url} target="_blank" rel="noopener noreferrer"
            aria-label={`TOP ${item.rank} ${ref.publisher || ""} 기사 원문 보기 (새 탭)`}>
            {ref.publisher ? `${ref.publisher} 원문` : "원문 보기"} <span aria-hidden="true">↗</span>
          </a>
        ))}
      </div>}
    </div>
  );
}
