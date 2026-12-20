import { youtubeChannelName } from "./youtubeChannels";
import { Action, type Controller } from "./shared";
import PlatformCard from "./PlatformCard";

export function PlatformChoice({ c, platform, label, checked, onChange, meta = null, metaError = false, single = true }: {
  meta?: Record<string,any>[] | null; metaError?: boolean; c: Controller; platform: string; label: string; checked: boolean; onChange: (checked: boolean) => void; single?: boolean;
}) {
  const records = c.list("accounts").filter(a => a.platform === platform);
  const connected = records.filter(a => a.status === "connected" && a.api_ready === true);
  const isMeta = platform === "instagram" || platform === "facebook";
  const ready = (meta ?? []).filter(a => a[platform+"Ready"]);
  const instagramOrFacebook = isMeta;
  const accountNames = connected.map(a => platform === "youtube" ? youtubeChannelName(a) : a.label).filter(Boolean).join(", ");
  const metaNames = ready.map(a => platform === "instagram" && a.instagramName ? "@"+a.instagramName : a.label).join(", ");
  const status = isMeta ? (metaError ? "상태 확인 실패" : meta === null ? "확인 중…" : ready.length ? "연결됨 · "+metaNames : meta.some(a=>a[platform === "instagram"?"instagramId":"pageId"]) ? "게시 권한 확인 필요" : "계정 연결 필요") : connected.length ? "연결됨" :
    records.some(a => a.status === "connecting") ? "연결 중" :
    records.some(a => a.label && a.label !== "YouTube 연결 중") ? "재연결 필요" : "계정 연결 필요";
  return <PlatformCard platform={platform} label={label}
    type={single ? "radio" : "checkbox"} name={single ? "video-platform" : undefined}
    aria-label={label + " 검토 대상"} checked={checked} onChange={e => onChange(e.target.checked)}
    status={status + (!instagramOrFacebook && accountNames ? " · " + accountNames : "")}
    settings={platform === "tiktok" ? <button type="button" onClick={()=>onChange(true)}>계정 설정</button> : <Action c={c} id="publishing_account" context={{platform}}>계정 설정</Action>} />;
}
