import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  Sparkles,
  Download,
  Box,
  Palette,
  Camera,
  Paintbrush,
  Brush,
  Pencil,
} from "lucide-react";
import { safeMedia, type Item } from "../contracts";
import {
  Panel,
  Empty,
  State,
  Select,
  ActionButton,
  type Controller,
} from "./shared";
import { imagePrompt, imageDescription } from "./imagePrompt";
import FeedImageHistory from "./FeedImageHistory";
import ImageResultPreview from "./ImageResultPreview";
import ImageMotionPanel from "./ImageMotionPanel";
export default function ImageStudio({
  c,
  tabs,
}: {
  c: Controller;
  tabs: ReactNode;
}) {
  const [textMode, setTextMode] = useState("auto");
  const [videoOpen,setVideoOpen]=useState(false);
  const [preparing, setPreparing] = useState(false);
  const [prepareError, setPrepareError] = useState("");
  const prepareLock = useRef(false);
  const [newMode, setNewMode] = useState(false);
  const [imageText, setImageText] = useState("");
  const [preview, setPreview] = useState<Item | null>(null);
  const knownIds = useRef<Set<number>>(new Set());
  const promptInput = useRef<HTMLTextAreaElement>(null);
  const [topicBusy, setTopicBusy] = useState(false);
  const [topicNote, setTopicNote] = useState("");
  const [topicReview, setTopicReview] = useState<{id:string, token:string} | null>(null);

  const [prompt, setPrompt] = useState(""),
    [style, setStyle] = useState(""),
    [options, setOptions] = useState<Item>({}),
    [id, setId] = useState<number | null>(()=>Number(new URLSearchParams(location.search).get("draft_id")) || null);
  const drafts = c.list("drafts").map((x): Item => {
    const display = imageDescription(String(x.prompt || x.title || ""));
    return {...x, title:display.title, displayStyle:display.style, displayRequest:display.request};
  }),
    selected = newMode ? undefined : drafts.find((x) => x.id === id) ?? drafts[0],
    success = drafts.filter(
      (x) => x.status === "success" && safeMedia(x.mediaUrl),
    );
  useEffect(() => {
    setOptions(c.view?.catalog.imageDefaults ?? {});
  }, [c.view?.catalog.imageDefaults]);
  useEffect(() => {
    if (!newMode) return;
    const fresh = drafts.find(x => !knownIds.current.has(x.id));
    if (fresh) { setId(fresh.id); setNewMode(false); }
  }, [drafts, newMode]);
  function startNew() {
    knownIds.current = new Set(drafts.map(x => x.id));
    setNewMode(true); setId(null); setPrompt(""); setImageText(""); setTextMode("auto"); setPreview(null); setPrepareError("");setVideoOpen(false); setTopicNote(""); setTopicReview(null);
    promptInput.current?.focus();
  }
  async function suggestTopic() {
    if (prepareLock.current || !c.view?.commandsAvailable || !c.view.csrfToken) return;
    prepareLock.current = true; setPreparing(true); setTopicBusy(true); setTopicNote("");
    try {
      const id = topicReview?.id ?? crypto.randomUUID().replaceAll("-", "");
      const response = await fetch("/api/image-studio/topic", {method:"POST", credentials:"same-origin",
        headers:{Accept:"application/json"}, body:new URLSearchParams({csrf_token:c.view.csrfToken,
          request_id:id, consent:"true", review_token:topicReview?.token ?? ""})});
      const data = await response.json();
      if (response.status === 409 && typeof data.review_token === "string") {
        setTopicReview({id,token:data.review_token}); setTopicNote(data.detail); return;
      }
      setTopicReview(null);
      if (!response.ok || typeof data.topic !== "string" || !data.topic.trim() || typeof data.caption !== "string" || !data.caption.trim())
        throw new Error(typeof data.detail === "string" ? data.detail : "Claude 주제 생성 상태를 확인하세요.");
      setPrompt(data.topic); setImageText(data.caption); if (textMode !== "none") setTextMode("manual");
    } catch (error) {
      setTopicNote(error instanceof Error ? error.message : "Claude 주제를 받지 못했습니다.");
    } finally { prepareLock.current=false; setPreparing(false); setTopicBusy(false); }
  }
  const styles = [
      "3D 애니메이션",
      "애니메이션",
      "실사풍",
      "일러스트",
      "만화풍",
      "스케치",
    ],
    context = {
      prompt: imagePrompt(prompt, style, textMode, imageText),
      ...options,
    },
    blocked = selected?.outputId != null;
  async function prepareImage() {
    if (prepareLock.current || !prompt.trim() || (textMode === "manual" && !imageText.trim()) || !c.view?.csrfToken || !c.view.commandsAvailable) return;
    prepareLock.current = true; setPreparing(true); setPrepareError("");
    try {
      const body = new URLSearchParams({csrf_token:c.view.csrfToken,prompt:context.prompt,
        provider:String(options.provider ?? "openai"),model:String(options.model ?? ""),size:String(options.size ?? ""),quality:String(options.quality ?? "")});
      const response = await fetch("/image-studio/drafts", {method:"POST",credentials:"same-origin",headers:{Accept:"application/json"},body});
      const data = await response.json();
      if (!response.ok || !Number.isSafeInteger(data.draft_id) || data.draft_id < 1)
        throw new Error(typeof data.detail === "string" ? data.detail : "초안 저장 상태를 확인하세요.");
      setId(data.draft_id); setNewMode(false);
      await c.load();
      c.open("creation_generate", {identifier:data.draft_id});
    } catch (error) { setPrepareError(error instanceof Error ? error.message : "초안을 준비하지 못했습니다."); }
    finally { prepareLock.current = false; setPreparing(false); }
  }
  function choose(x: Item) {
    setNewMode(false); setId(x.id); setVideoOpen(false);
  }
  return (
    <>
      <div className="core-image-grid">
        <div className="core-image-input">
          {tabs}
          <Panel title="이미지 주제 입력" tools={<>
            <button type="button" disabled={preparing || !c.view?.csrfToken || !c.view.commandsAvailable}
              onClick={suggestTopic} title="연결된 Claude로 주제 1개 생성 · API 사용료 발생">
              {topicBusy ? "Claude 생성 중…" : topicReview ? "확인 · 주제 1개 생성" : "AI 주제 무작위 · Claude"}
            </button>
            <button type="button" disabled={preparing} onClick={startNew}>새로 만들기</button></>}>
            {topicNote && <p role="status">{topicNote}</p>}
            <label>
              프롬프트
              <textarea
                ref={promptInput}
                disabled={topicBusy} aria-label="이미지 프롬프트"
                maxLength={3500}
                placeholder="만들고 싶은 이미지를 설명해 주세요."
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
              />
            </label>
            <label>이미지 문구
              <select disabled={topicBusy} aria-label="이미지 문구 만들기" value={textMode} onChange={e => setTextMode(e.target.value)}>
                <option value="auto">AI가 문구와 디자인 만들기</option>
                <option value="manual">문구 직접 입력</option><option value="none">문구 없이</option>
              </select>
            </label>
            {textMode === "manual" && <label>이미지에 넣을 짧은 문구
              <input disabled={topicBusy} aria-label="이미지에 넣을 짧은 문구" maxLength={120} value={imageText}
                placeholder="예: 오늘도 나답게" onChange={e => setImageText(e.target.value)}/>
            </label>}
            <div className="core-tags">
              {["여행", "일상", "판타지", "도시", "자연"].map((x) => (
                <button
                  key={x}
                  disabled={topicBusy} onClick={() => setPrompt((p) => `${p}${p ? ", " : ""}${x}`)}
                >
                  {x}
                </button>
              ))}
            </div>
          </Panel>
          <Panel title="스타일 선택" tools={<button type="button" disabled={preparing} onClick={() => {
            const choices = styles.filter(s => s !== style);
            setStyle(choices[Math.floor(Math.random() * choices.length)]);
          }}>스타일 무작위</button>}>
            <div className="core-style-options">
              {styles.map((s, index) => {
                const Icon = [Box, Palette, Camera, Paintbrush, Brush, Pencil][
                  index
                ];
                return (
                  <button
                    key={s}
                    aria-pressed={style === s}
                    onClick={() => setStyle(style === s ? "" : s)}
                  >
                    <Icon size={26} />
                    {s}
                  </button>
                );
              })}
            </div>
          </Panel>
          <Panel title="모델 · 생성 설정">
            <Select
              label="이미지 모델"
              value={options.model}
              onChange={(v) => setOptions({ ...options, model: v })}
              options={c.view?.catalog.imageModels ?? []}
            />
            <div className="core-two-fields">
              <Select
                label="화면 비율 · 크기"
                value={options.size}
                onChange={(v) => setOptions({ ...options, size: v })}
                options={c.view?.catalog.sizes ?? {}}
              />
              <Select
                label="이미지 품질"
                value={options.quality}
                onChange={(v) => setOptions({ ...options, quality: v })}
                options={c.view?.catalog.qualities ?? {}}
              />
            </div>
            <div className="core-actions">
              <button type="button" className="primary" onClick={() => void prepareImage()}
                disabled={preparing || !prompt.trim() || (textMode === "manual" && !imageText.trim())}>
                <Sparkles size={16}/>{preparing ? "생성 준비 중…" : "이미지 만들기"}
              </button>
              <ActionButton c={c} id="creation_defaults" context={options}>
                다음 작업 기본값 저장
              </ActionButton>
            </div>
            {prepareError && <p role="alert">{prepareError}</p>}
            <details><summary>참조 이미지 사용 · 선택</summary>
              <ActionButton c={c} id="creation_draft" context={context} disabled={!prompt.trim() || preparing}>참조 이미지 첨부</ActionButton>
            </details>
            {drafts.some(x=>x.status!=='success') && <details><summary>완료되지 않은 작업</summary>
              {drafts.filter(x=>x.status!=='success').map(x=><button type="button" key={x.id} onClick={()=>choose(x)}>{x.title} · {x.status}</button>)}
            </details>}
          </Panel>
        </div>
        <Panel
          title="생성 결과"
          className="core-image-result"
          tools={selected && <State value={selected.status} />}
        >
          {selected?.status === "success" && safeMedia(selected.mediaUrl) ?
            <div className="image-result-stage"><button type="button" className="image-result-photo" aria-label="생성 이미지 크게 보기" onClick={() => setPreview(selected)}>
              <img src={safeMedia(selected.mediaUrl)!} alt="실제 생성 결과" />
            </button><div className="image-result-tools"><button type="button" onClick={()=>setPreview(selected)}>크게 보기</button>
              </div></div> : <Empty>{newMode ? "만들고 싶은 이미지를 입력하고 이미지 만들기를 누르세요." : "생성된 이미지가 없습니다."}</Empty>}
          <div className="core-actions">
            {selected && (
              <>
                <ActionButton
                  c={c}
                  id="creation_generate"
                  context={{ identifier: selected.id }}
                  disabled={blocked}
                  primary
                >
                  <Sparkles size={16} />
                  생성 조건 확인
                </ActionButton>
                <ActionButton
                  c={c}
                  id="creation_reuse"
                  context={{ identifier: selected.id }}
                  disabled={
                    selected.status !== "success" ||
                    !safeMedia(selected.mediaUrl)
                  }
                >
                  검토 후 재사용
                </ActionButton>
              </>
            )}
            {safeMedia(selected?.mediaUrl) && (
              <a
                href={`${safeMedia(selected?.mediaUrl)}?download=true`}
                download
              >
                <Download size={15} />
                다운로드
              </a>
            )}
            {selected?.status === 'success' && safeMedia(selected.mediaUrl) && <button type="button" onClick={()=>setVideoOpen(v=>!v)}>
              {videoOpen?'영상 제작 닫기':'이 이미지로 영상 만들기'}
            </button>}
          </div>
          {selected?.status==='success' && <ImageMotionPanel key={selected.id} c={c} draftId={selected.id} topic={selected.displayRequest || selected.title} expanded={videoOpen}/>}
          {selected && (
            <div className="core-saved-selection">
              <strong>{selected.title}</strong>
              {(selected.displayRequest !== selected.title || selected.displayStyle) && <details><summary>제작 내용 보기</summary>
                {selected.displayRequest !== selected.title && <p>{selected.displayRequest}</p>}
                {selected.displayStyle && <small>스타일 · {selected.displayStyle}</small>}
              </details>}
              <small>
                {selected.selection?.model} · {selected.selection?.size} ·{" "}
                {selected.selection?.quality}
              </small>
            </div>
          )}
          <p className="core-warning">
            {selected?.outputId != null
                ? "기존 생성 결과·실패·결과 불명 기록은 보존됩니다. 자동 재요청하지 않습니다."
                : "이미지 요금은 모델·크기·품질·사용량에 따라 달라집니다. 비용 확인 전에는 생성하지 않습니다."}
          </p>
        </Panel>
      </div>
      {preview && <ImageResultPreview item={preview} onClose={() => setPreview(null)}/>}
      <Panel title="최근 생성 이미지" className="core-recent-panel">
        <FeedImageHistory kind="image" entries={success.map(x=>({batch:{id:x.id},item:{rank:1,mediaUrl:x.mediaUrl,content:{title:x.title}}}))}
          busy={preparing} csrf={c.view?.csrfToken ?? ""}
          onOpen={entry=>{const item=success.find(x=>x.id===entry.batch.id);if(item){choose(item);setPreview(item);}}}
          onRemoved={async()=>{setPreview(null);setId(null);await c.load();}}/>
      </Panel>
    </>
  );
}
