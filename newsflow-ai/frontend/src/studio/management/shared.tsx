import { useEffect, useState, type ReactNode } from "react";
import {
  RefreshCw,
  FolderOpen,
  Film,
  Image as ImageIcon,
  Download,
  ShieldCheck,
  Settings2,
  Layers3,
  FolderSearch,
  CalendarClock,
  History,
  ClipboardCheck,
  ChartColumn,
  MonitorCog,
  Rss,
  SlidersHorizontal,
} from "lucide-react";
import { actions, status, safeMedia, characterReferenceThumbnail, type Item } from "../contracts";
import { Thumbnail } from "../Thumbnail";
import { useStudio } from "../core/shared";
export type Controller = ReturnType<typeof useManagement>;
export function useManagement(module: string) {
  const c = useStudio(module),
    [publishing, setPublishing] = useState<Item | null>(null),
    [extraError, setExtraError] = useState("");
  useEffect(() => {
    let active = true;
    setExtraError("");
    if (!c.view || c.view.module !== module) return;
    if (module !== "settings" && module !== "analytics") return;
    fetch("/api/studio/modules/publishing?section=" + (module === "analytics" ? "analytics" : "accounts"), {
      credentials: "same-origin", cache: "no-store",
    }).then(response => {
      if (!response.ok) throw Error("게시 계정 정보를 확인하지 못했습니다.");
      return response.json();
    }).then(p => { if (active) setPublishing(p); })
      .catch(e => { if (active) setExtraError(String(e.message)); });
    return () => {
      active = false;
    };
  }, [module, c.view]);
  return { ...c, publishing: module === "publishing" ? c.view : publishing, extraError };
}
export function Panel({
  title,
  children,
  tools,
  className = "",
}: {
  title: string;
  children: ReactNode;
  tools?: ReactNode;
  className?: string;
}) {
  const Icon = /검색/.test(title)
    ? FolderSearch
    : /실행 기록|요청 기록|이력/.test(title)
      ? History
      : /일정|예약|기간/.test(title)
        ? CalendarClock
        : /Windows|시스템/.test(title)
          ? MonitorCog
          : /출처|수집/.test(title)
            ? Rss
            : /설정|기본값/.test(title)
              ? SlidersHorizontal
              : /성과|비용|사용량/.test(title)
                ? ChartColumn
                : /승인|검토/.test(title)
                  ? ClipboardCheck
                  : /유형|현황/.test(title)
                    ? Settings2
                    : Layers3;
  return (
    <section className={"mg-panel " + className}>
      <header>
        <h2>
          <Icon className="mg-heading-mark" aria-hidden="true" />
          {title}
        </h2>
        {tools}
      </header>
      {children}
    </section>
  );
}
export function Empty({
  children = "저장된 기록이 없습니다.",
}: {
  children?: ReactNode;
}) {
  return (
    <div className="mg-empty">
      <FolderOpen size={28} />
      <span>{children}</span>
    </div>
  );
}
export function Badge({ value }: { value: unknown }) {
  const v = String(value ?? "pending");
  return (
    <span
      className={
        "mg-badge " +
        (/unknown|fail|blocked|missing/.test(v)
          ? "warn"
          : /success|complete|active/.test(v)
            ? "good"
            : "")
      }
    >
      {status[v] ?? v}
    </span>
  );
}
export function Action({
  c,
  id,
  context = {},
  children,
  primary = false,
  disabled = false,
}: {
  c: Controller;
  id: string;
  context?: Item;
  children?: ReactNode;
  primary?: boolean;
  disabled?: boolean;
}) {
  const a = actions.find((a) => a.id === id);
  return (
    <button
      type="button"
      className={primary ? "mg-primary" : ""}
      disabled={disabled || !a || a.unsupported || !c.view?.commandsAvailable}
      title={a?.reason}
      onClick={() => c.open(id, context)}
    >
      {children ?? a?.label ?? id}
    </button>
  );
}
export function date(v: unknown) {
  if (!v) return "미정";
  const d = new Date(String(v));
  return Number.isFinite(d.getTime())
    ? new Intl.DateTimeFormat("ko-KR", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        timeZone: "Asia/Seoul",
      }).format(d)
    : String(v);
}
export const platforms = [
  { id: "instagram", label: "Instagram Reels · 피드", symbol: "◎" },
  { id: "youtube", label: "YouTube Shorts", symbol: "▶" },
  { id: "tiktok", label: "TikTok", symbol: "♪" },
  { id: "facebook", label: "Facebook Reels", symbol: "f" },
];
export function PlatformIcon({ id }: { id: string }) {
  const p = platforms.find((p) => p.id === id);
  const shapes: Record<string, ReactNode> = {
    instagram: <g fill="none" stroke="currentColor" strokeWidth="2"><rect x="3" y="3" width="18" height="18" rx="5"/><circle cx="12" cy="12" r="4.2"/><circle cx="17.6" cy="6.6" r="1" fill="currentColor" stroke="none"/></g>,
    youtube: <path fill="currentColor" d="M8 5.5v13l11-6.5z"/>,
    tiktok: <path fill="currentColor" d="M14 2h3a5 5 0 0 0 5 5v3a8 8 0 0 1-5-1.7v7.2a6.5 6.5 0 1 1-7-6.5v3.3a3.2 3.2 0 1 0 4 3.2z"/>,
  };
  return <span aria-hidden="true" className={"mg-platform-icon " + id}>{shapes[id] ?
    <svg viewBox="0 0 24 24" width="80%" height="80%" focusable="false">{shapes[id]}</svg> : p?.symbol ?? "◈"}</span>;
}
export function Media({
  url,
  image = false,
  label = "콘텐츠 미리보기",
}: {
  url?: unknown;
  image?: boolean;
  label?: string;
}) {
  const src = copiedReferenceMedia(url) || safeMedia(url);
  return (
    <div
      className={"mg-media " + (image ? "image" : "portrait")}
      aria-label={label}
    >
      {src ? (
        image ? (
          <Thumbnail src={src} alt={label} eager />
        ) : (
          <video
            src={src}
            controls
            playsInline
            preload="metadata"
            aria-label={label}
          />
        )
      ) : (
        <Empty>
          <Film size={28} />
          미리보기 파일 없음
        </Empty>
      )}
    </div>
  );
}
export function copiedReferenceMedia(v: unknown) {
  return typeof v === "string" &&
    /^\/api\/samples\/[a-z0-9-]+\/copy-file$/.test(v)
    ? v
    : null;
}
export function Thumb({ item }: { item: Item }) {
  let src =
    item.referenceOnly && item.kind === "image"
      ? copiedReferenceMedia(item.mediaUrl)
      : safeMedia(item.thumbnailUrl);
  if (src?.startsWith("/studio/assets/design-art-")) src = null;
  if (!src && item.kind === "news") {
    const media = safeMedia(item.mediaUrl);
    if (media && /^\/video\/jobs\/\d+\/file$/.test(media))
      src = media.replace(/\/file$/, "/thumbnail");
  }
  const reference = !src ? characterReferenceThumbnail(item) : null;
  if (reference) src=reference;
  return (
    <div className="mg-thumb">
      {src ? (
        <Thumbnail src={src} alt={`${item.title || "콘텐츠"}${reference ? " · 참조 이미지" : " 썸네일"}`} />
      ) : (
        <span>
          <ImageIcon size={24} />
          미리보기 없음
        </span>
      )}
      {reference && <small className="mg-thumb-reference">참조 이미지</small>}
    </div>
  );
}
export function Accounts({
  c,
  compact = false,
  onConfigure,
  metaAccounts,
}: {
  c: Controller;
  compact?: boolean;
  onConfigure?: (platform: string) => void;
  metaAccounts?: Item[];
}) {
  const accounts = c.publishing?.collections?.accounts;
  const cards = platforms.flatMap((p) => {
    const rows = onConfigure && ["facebook", "instagram"].includes(p.id)
      ? (metaAccounts ?? []).filter((a: Item) => p.id === "facebook" || a.instagramId)
      : accounts?.filter((a: Item) => a.platform === p.id) ?? [];
    if (onConfigure && p.id === 'tiktok') return [{ p, rows: [], key: p.id }];
    if (p.id === 'youtube' && onConfigure) {
      const ready = rows.filter((a: Item) => a.status === 'connected' && a.api_ready === true);
      return [{ p, rows: ready, key: p.id }];
    }
    return rows.length
      ? rows.map((a: Item) => ({ p, rows: [a], key: p.id + a.id }))
      : [{ p, rows: [], key: p.id }];
  });
  return (
    <div className={compact ? "mg-accounts compact" : "mg-accounts"}>
      {cards.map(({ p, rows, key }) => {
        return (
          <article key={key}>
            <h3>
              <PlatformIcon id={p.id} />
              {onConfigure && p.id === "facebook" ? "Facebook 페이지" : p.label}
            </h3>
            {onConfigure && p.id === "tiktok" ? <p>게시 초안만 지원</p> : rows.length ? (
              rows.map((a: Item) => (
                <p key={a.id}>
                  <strong>{a.label || `계정 #${a.id}`}</strong>
                  <small>{onConfigure && ["facebook", "instagram"].includes(p.id)
                    ? (a.state === "connected" ? "연결됨 · 게시 전 권한 확인" : "재연결 또는 권한 확인 필요")
                    : p.id === 'youtube' && a.status === 'connected' && a.api_ready === true ? '채널 연결됨' : "등록됨 · 실제 인증/권한 미검증"}</small>
                </p>
              ))
            ) : (
              <p>{accounts ? (p.id === 'youtube' ? '연결된 채널 없음' : '등록 계정 없음') : '계정 정보 미확인'}</p>
            )}
            {!(onConfigure && p.id === "tiktok") && <Badge
              value={
                onConfigure && ["facebook", "instagram"].includes(p.id)
                  ? rows.some((a: Item) => a.state === "connected") ? "active" : "연결 필요"
                  : p.id === 'youtube' && onConfigure ? (rows.length ? 'active' : '연결 필요')
                  : ["tiktok", "facebook"].includes(p.id) ? "blocked" : "review_required"
              }
            />}
            {onConfigure ? (p.id !== "tiktok" &&
              <button type="button" aria-label={`${p.id} 계정 설정`} onClick={() => onConfigure(p.id)}>계정 설정</button>
            ) : (
              <Action c={c} id="publishing_account" context={{ platform: p.id }}>계정 설정</Action>
            )}
          </article>
        );
      })}
    </div>
  );
}
export function Advanced({ c, module }: { c: Controller; module: string }) {
  return (
    <details className="mg-advanced">
      <summary>
        <ShieldCheck size={16} />
        기존 상세 기능 · 승인 및 복구
      </summary>
      <p>
        선택하면 기존 검토 창을 엽니다. 유료 실행·계정 인증·공개 게시의 승인을
        대신하지 않습니다.
      </p>
      <div className="mg-actions">
        {actions
          .filter((a) => a.module === module)
          .map((a) => (
            <Action key={a.id} c={c} id={a.id} />
          ))}
      </div>
    </details>
  );
}
export function Refresh({ c }: { c: Controller }) {
  return (
    <button
      aria-label="관리 화면 새로고침"
      onClick={() => void c.load()}
      disabled={c.loading}
    >
      <RefreshCw size={17} />
    </button>
  );
}
export function DownloadLink({ url }: { url: unknown }) {
  const src = copiedReferenceMedia(url) || safeMedia(url);
  return src ? (
    <a className="mg-button" href={src + "?download=true"} download>
      <Download size={16} />
      다운로드
    </a>
  ) : null;
}

export function withinPeriod(value: unknown, days: string) {
  if (days === "all") return true;
  const raw = String(value ?? ""),
    day = 86400000,
    today = Math.floor((Date.now() + 9 * 3600000) / day);
  const t = /^\d{4}-\d{2}-\d{2}$/.test(raw)
    ? Date.parse(raw + "T00:00:00Z")
    : Date.parse(raw) + 9 * 3600000;
  const index = Math.floor(t / day);
  return (
    Number.isFinite(index) &&
    index <= today &&
    index >= today - Number(days) + 1
  );
}
