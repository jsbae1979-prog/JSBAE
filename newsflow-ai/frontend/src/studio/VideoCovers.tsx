import { useEffect, useState } from "react";
import "./videoCovers.css";

type Slot = "a" | "b";
type Pair = {
  csrfToken: string;
  version: string;
  selected: Slot;
  urls: Record<Slot, string>;
  labels: Record<Slot, string>;
};
const path = "/api/studio/video-covers/";
export function coverKey(url: unknown) {
  if (typeof url !== "string") return "";
  const studio = /^\/api\/character-studio\/projects\/([0-9a-f]{32})\/assets\/(?:final-[1-9]\d*\.mp4|cover-[0-9a-f]{64}\.jpg)$/.exec(url);
  if (studio) return "studio-"+studio[1];
  const render = /^\/video\/jobs\/([1-9]\d*)\/(?:file|thumbnail)$/.exec(url);
  const motion = /^\/character\/([a-f0-9]{32})\/(?:file|clips\/1)$/.exec(url)
    ?? /^\/api\/studio\/characters\/([a-f0-9]{32})\/reference$/.exec(url);
  return render ? "news-"+render[1] : motion ? "character-"+motion[1] :
    /^\/api\/studio\/video-covers\/(news-[1-9]\d*|(?:studio|character)-[0-9a-f]{32})\/cover-[a-f0-9]{64}\.jpg$/.exec(url)?.[1] ?? "";
}
const eventName = "newsflow-cover-choice";
export function useSelectedCover(src: string | null) {
  const key = coverKey(src);
  const [choice, setChoice] = useState<{key:string; url:string}>();
  useEffect(() => {
    if (!key) return;
    function sync(e: Event) {
      const next = (e as CustomEvent).detail;
      if (next?.key === key && coverKey(next.url) === key && next.url.startsWith(path)) setChoice(next);
    }
    window.addEventListener(eventName, sync);
    return () => window.removeEventListener(eventName, sync);
  }, [key]);
  return choice && choice.key === key ? choice.url : src;
}

export function VideoCovers({url}: {url?:unknown}) {
  const id = coverKey(url);
  return id ? <Picker key={String(url)} id={id}/> : null;
}

function Picker({id}: {id:string}) {
  const [pair, setPair] = useState<Pair>();
  const [busy, setBusy] = useState(true);
  const [retry, setRetry] = useState(0);
  const [error, setError] = useState("");
  async function load(signal?: AbortSignal, slot?: Slot) {
    const endpoint = path + id;
    setBusy(true);
    setError("");
    try {
      const read = async (body?: URLSearchParams) => {
        const res = await fetch(endpoint, {method:body?"POST":"GET", credentials:"same-origin",cache:"no-store",body,signal});
        if (!res.ok) throw new Error(String(res.status));
        return await res.json() as Pair;
      };
      let result = slot && pair ? pair : await read();
      if (slot || !result.urls) {
        result = await read(new URLSearchParams({csrf_token:result.csrfToken, version:result.version, choice:slot ?? "prepare"}));
      }
      if (!result.urls || !result.urls[result.selected] ||
          ![result.urls.a,result.urls.b].every(u=>coverKey(u)===id && u.startsWith(path))) throw new Error();
      if (signal?.aborted) return;
      setPair(result);
      window.dispatchEvent(new CustomEvent(eventName,{detail:{key:id,url:result.urls[result.selected]}}));
    } catch (e) {
      if (!signal?.aborted) setError(e instanceof Error && e.message==="409"?"완성본이 변경됐습니다.":"썸네일을 확인하지 못했습니다.");
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  }
  useEffect(() => {
    const controller = new AbortController();
    void load(controller.signal);
    return () => controller.abort();
  }, [retry]);
  return <section className="nf-covers" aria-label="대표 썸네일" aria-busy={busy}>
    <header><strong>대표 썸네일</strong><small role="status">{busy ? pair ? "저장 중…" : "두 장 준비 중…" : error ? "" : "선택 즉시 저장"}</small></header>
    {pair && <div className="nf-pair">{(["a","b"] as const).map(slot => {
      const active = slot === pair.selected, name = "썸네일 "+slot.toUpperCase();
      return <div key={slot}>
        <button type="button" aria-label={name+" 선택"} aria-pressed={active} disabled={busy}
          onClick={()=>{if(!active)void load(undefined,slot);}}>
          <img alt={name} src={pair.urls[slot]}/>
          <span>{slot.toUpperCase()} {active?"✓ 대표":pair.labels[slot]}</span>
        </button>
        <a href={pair.urls[slot]} download={"썸네일-"+id.slice(-6)+"-"+slot.toUpperCase()+".jpg"} aria-label={name+" 저장"}>↓ JPG 저장</a>
      </div>;
    })}</div>}
    {error && <div role="alert">{error} <button type="button" disabled={busy} onClick={()=>setRetry(v=>v+1)}>다시 확인</button></div>}
  </section>;
}

export function useCoverName(project?: {mediaUrl?:string; thumbnailUrl?:string}) {
  const src = useSelectedCover(project?.mediaUrl ?? null);
  const image = src === project?.mediaUrl ? project?.thumbnailUrl : src;
  return image?.match(/\/(cover-[a-f0-9]{64}\.jpg)$/)?.[1] ?? "";
}

export function useYouTubeReceipt(url: string, display: (text:string)=>void) {
  const [receipt, setReceipt] = useState(0);
  useEffect(()=>{
    const key = coverKey(url);
    if (!receipt || !key.startsWith("news-")) return;
    const abort = new AbortController();
    let attempts = 0;
    let timer: number;
    const check = async () => {
      try {
        const res = await fetch(path+key+"?receipt="+receipt,{signal:abort.signal,credentials:"same-origin",cache:"no-store"});
        if(res.ok) {
          const msg = (await res.json()).message;
          if(abort.signal.aborted) return;
          if(typeof msg==="string" && msg.includes(" · 표지 ")) {
            display(msg);
            if(!/표지 (영상 처리 후|썸네일 전송)/.test(msg)) return;
          }
        }
      } catch { /* Only the local receipt is read. Never retry the upload. */ }
      if(!abort.signal.aborted && ++attempts<110) timer=window.setTimeout(check,attempts<10?5000:20000);
    };
    timer=window.setTimeout(check,5000);
    return ()=>{abort.abort();window.clearTimeout(timer);};
  },[receipt,url,display]);
  return setReceipt;
}
