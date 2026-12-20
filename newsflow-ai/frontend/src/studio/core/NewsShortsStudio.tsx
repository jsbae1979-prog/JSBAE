import { VideoCovers } from "../VideoCovers";
import { useNewsShortsRun } from "./useNewsShortsRun";
import { approveNewsScript, approveNewsVideo } from "./newsApproval";
import {ElevenVoicePicker} from "./ElevenVoicePicker";
import {VoicePreview} from "./VoicePreview";
import { useEffect, useRef, useState } from "react";
import {
  FileText,
  Sparkles,
  Save,
  Film,
  ChevronRight,
  SlidersHorizontal,
} from "lucide-react";
import { actions, type Item } from "../contracts";
import { submitOriginal } from "../CommandDialog";
import {
  ActionButton,
  Empty,
  Media,
  Panel,
  Select,
  State,
  type Controller,
} from "./shared";
import RankedNewsCard from "./RankedNewsCard";
export default function NewsShortsStudio({
  c,
  onNavigate,
}: {
  c: Controller;
  onNavigate: (page: string) => void;
}) {
  const voiceInitialized=useRef(false);
  const startingAuto = useRef(false);
  const [autoStage, setAutoStage] = useState("");
  const [videoModel, setVideoModel] = useState<string | null>(null);
  const videoModels: Item[] = c.view?.catalog.newsVideoModels ?? [];
  const selectedModel = videoModel ?? c.view?.catalog.newsVideoDefault ?? "";
  const modelReady = videoModels.some(m => m.path === selectedModel);
  const selectedModelInfo = videoModels.find(m => m.path === selectedModel);
  const selectedPreset = (c.view?.catalog.newsVideoPresets ?? []).find((m: Item) => m.path === selectedModel);

  const [archiveId, setArchiveId] = useState<number | null>(
    () => Number(new URLSearchParams(location.search).get("draft_id")) || null,
  );
  const [rank, setRank] = useState(
      () => Number(new URLSearchParams(location.search).get("rank")) || 1,
    ),
    [duration, setDuration] = useState("20"),
    [voice, setVoice] = useState("offline-silence"),
    [subtitle, setSubtitle] = useState("48:1420"),
    [visual, setVisual] = useState("news"),
    [voiceReady,setVoiceReady] = useState(false);
  useEffect(()=>{
    if(!voiceInitialized.current&&c.view){
      const saved=c.view.formDefaults?.video_render?.voice;
      if(typeof saved==="string")setVoice(saved);
      voiceInitialized.current=true;
    }
  },[c.view]);
  const [editor, setEditor] = useState<Item | null>(null),
    [dirty, setDirty] = useState(false),
    [busy, setBusy] = useState(false),
    [scene, setScene] = useState(0),
    [scriptView, setScriptView] = useState("edit"),
    [imagePaths, setImagePaths] = useState<Record<number, string>>({});
  const rows = c.context?.top3 ?? [],
    chosen = rows.find((x: Item) => x.rank === rank),
    draft = c
      .list("drafts")
      .find((x) => x.id === (archiveId ?? chosen?.draftId)),
    editorVersion = useRef("");
  const live = useNewsShortsRun(draft?.id);
  const [expected, setExpected] = useState<{draftId:number;planId:number}|null>(null);
  useEffect(() => {
    if (expected && live?.draftId === expected.draftId && live.plan?.id >= expected.planId) setExpected(null);
  }, [expected, live]);
  const draftPlans = c.list("plans").filter((x: Item) => x.draft_id === draft?.id)
    .sort((a: Item,b: Item) => b.id-a.id);
  const plan = live && "plan" in live ? live.plan : draftPlans[0];
  const planScenes: Item[] = live?.scenes ?? c.list("scenes").filter((s: Item) => s.plan_id === plan?.id)
    .sort((a: Item,b: Item) => a.position-b.position);
  const generatedScenes = planScenes.filter((s: Item) => s.source === 'generated');
  const planRender = c.list('renders').find((r: Item) => plan?.render_job_id != null && r.id === plan.render_job_id);
  const planStatus = plan?.status === 'composing' && planRender?.status === 'success' ? 'composed'
    : plan?.status === 'composing' && planRender?.status === 'failed' ? 'compose_failed' : plan?.status;
  const hasSubmittedScene = planScenes.some((s: Item) => ['queued', 'in_progress', 'downloading'].includes(s.status));
  useEffect(() => {
    if (!plan || !c.view || planStatus !== 'generating' || !hasSubmittedScene) return;
    const action = actions.find(a => a.id === 'video_ai_save_scenes');
    if (!action) return;
    let inFlight = false;
    const check = () => {
      if (inFlight) return;
      inFlight = true;
      void submitOriginal(action, {plan_id:plan.id, revision:plan.revision}, c.view!, {}, {poll_existing:'true'})
        .then(() => c.load()).catch(() => { /* A worker or a changed revision owns the current state. */ })
        .finally(() => { inFlight = false; });
    };
    check();
    const timer = window.setInterval(check, 15000);
    return () => window.clearInterval(timer);
  }, [plan?.id, plan?.revision, planStatus, hasSubmittedScene]);
  useEffect(() => {
    if (!plan || !['generating', 'composing'].includes(planStatus)) return;
    const timer = window.setInterval(() => void c.load(), 10000);
    return () => window.clearInterval(timer);
  }, [plan?.id, planStatus, c.load]);
  useEffect(() => {
    if (plan && draft?.id === plan.draft_id) {
      setVisual('ai');
      if (planScenes[0]?.model_path) setVideoModel(planScenes[0].model_path);
    }
  }, [draft?.id, plan?.id]);
  useEffect(() => {
    if (draft?.duration) {
      setDuration(String(draft.duration));
      const longest = Math.max(0, ...(draft.content?.scenes ?? []).map((s: Item) => String(s.caption ?? '').length));
      setSubtitle(longest > 25 ? '40:1460' : longest > 15 ? '48:1420' : '56:1320');
    } else if (chosen) {
      setDuration(String(chosen.runningTime?.seconds ?? 20));
      setSubtitle('48:1420');
    }
  }, [draft?.id, draft?.duration, chosen?.articleId, chosen?.runningTime?.seconds]);
  const key = draft ? `studio-script-${draft.id}-${draft.revision}` : "";
  useEffect(() => {
    if (
      dirty &&
      draft &&
      editorVersion.current &&
      editorVersion.current !== key &&
      editorVersion.current.startsWith(`studio-script-${draft.id}-`)
    ) {
      c.setNotice(
        "새 저장 버전이 있습니다. 현재 편집과 원래 Revision을 보존했습니다. 고급 설정에서 최신본 열기 또는 이전 편집 복구를 선택하세요.",
      );
      return;
    }
    if (editorVersion.current === key) return;
    editorVersion.current = key;
    let value = draft?.content ? structuredClone(draft.content) : null,
      recovered = false;
    try {
      const saved = key && sessionStorage.getItem(key);
      if (saved) {
        const parsed = JSON.parse(saved);
        if (parsed && Array.isArray(parsed.scenes)) {
          value = parsed;
          recovered = true;
        }
      }
    } catch {
      c.setNotice("임시 대본 복원 자료를 확인하세요.");
    }
    setEditor(value);
    setDirty(recovered);
    setScene(0);
    setImagePaths(
      Object.fromEntries(
        (draft?.imageLinks ?? []).map((x: Item, i: number) => [
          i,
          x.mode === "manual" ? (x.name ?? "") : "",
        ]),
      ),
    );
  }, [key]);
  useEffect(() => {
    const guard = (e: BeforeUnloadEvent) => {
      if (dirty) {
        e.preventDefault();
        e.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [dirty]);
  function update(next: Item) {
    setEditor(next);
    setDirty(true);
    try {
      if (editorVersion.current)
        sessionStorage.setItem(editorVersion.current, JSON.stringify(next));
    } catch {
      c.setNotice("임시 복원 공간이 부족합니다. 대본을 저장하세요.");
    }
  }
  function choose(n: number) {
    if (
      dirty &&
      !window.confirm(
        "저장하지 않은 대본은 임시 복원본으로 남습니다. 다른 뉴스로 이동할까요?",
      )
    )
      return;
    setArchiveId(null);
    setRank(n);
  }
  async function startAutomatic() {
    if (startingAuto.current || !c.view?.csrfToken || !chosen || !modelReady || c.context?.selection?.stale) return;
    if (dirty) { c.setNotice("수정한 대본을 저장한 뒤 제작해 주세요."); return; }
    const reuse = draft?.id === chosen.draftId && draft?.sources?.original_review?.digest;
    if (!reuse && !approveNewsScript()) return;
    startingAuto.current = true;
    setBusy(true);
    const token = c.view.csrfToken;
    const post = async (path: string, values: Record<string, string>, expectJson = true) => {
      const body = new URLSearchParams({csrf_token: token, ...values});
      const response = await fetch(path, {method:'POST', body, credentials:'same-origin', redirect:'manual'});
      if (response.type === 'opaqueredirect' || response.status === 302 || response.status === 303) {
        if (expectJson) throw Error('작업 결과를 확인할 수 없습니다. 기존 작업을 확인해 주세요.');
        return {};
      }
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : `요청 상태를 확인해 주세요 (${response.status}).`);
      return data;
    };
    try {
      setAutoStage('기사를 바탕으로 대본을 만들고 있습니다.');
      const script = reuse ? {draft_id:draft!.id} : await post('/news/curation/generate', {
        analysis_id:String(c.context?.selection?.id), rank:String(rank), duration,
        consent:'true', automatic_result:'true', retry_known_script_failure:'true',
      });
      if (!Number.isSafeInteger(script.draft_id)) throw Error('생성된 대본을 확인해 주세요.');
      setArchiveId(script.draft_id);
      setAutoStage('장면과 영상 비용을 확인하고 있습니다.');
      const created = await post('/video/ai/plans', {
        draft_id:String(script.draft_id), duration, mode:'full', model_path:selectedModel,
        external_tts_consent: voice === 'elevenlabs' ? 'true' : 'false', automatic_result:'true',
      });
      if (!Number.isSafeInteger(created.plan_id)) throw Error('장면 계획을 확인해 주세요.');
      setExpected({draftId:script.draft_id, planId:created.plan_id});
      window.dispatchEvent(new Event('news-shorts-changed'));
      const response = await fetch(`/api/video/ai/plans/${created.plan_id}/estimate`, {credentials:'same-origin'});
      const quote = await response.json();
      if (!response.ok || !quote.estimate?.can_submit) throw Error(quote.estimate?.problems?.join(' ') || '영상 비용과 설정을 확인해 주세요.');
      if (!approveNewsVideo(selectedModel, quote.estimate, voice)) {
        setAutoStage('견적 확인에서 취소했습니다. 영상 생성을 요청하지 않았습니다.');
        await c.load();
        return;
      }
      setAutoStage('AI 장면 생성을 시작하고 있습니다.');
      await post(`/video/ai/plans/${created.plan_id}/confirm`, {
        revision:String(quote.revision), shown_total:String(quote.estimate.total),
        confirmed:'true', automatic_preview:'true',
      }, false);
      setAutoStage('AI 장면 생성 중입니다. 완료되면 음성과 자막을 자동으로 합성합니다.');
      await c.load();
    } catch (error) {
      setAutoStage('자동 제작이 멈췄습니다. 기존 작업을 확인해 주세요.');
      c.setNotice(error instanceof Error ? error.message : '작업 상태를 확인해 주세요.');
      await c.load();
    } finally {
      startingAuto.current = false;
      setBusy(false);
    }
  }
  async function recomposeSavedScript() {
    if (!plan || !draft || !c.view?.csrfToken || busy || dirty) return;
    setBusy(true);
    try {
      setAutoStage('기존 장면을 확인하고 수정된 대본을 반영합니다.');
      const form = (values: Record<string, string>) => new URLSearchParams({csrf_token:c.view!.csrfToken, ...values});
      const copy = await fetch(`/video/ai/plans/${plan.id}/rebase`, {method:'POST', credentials:'same-origin',
        body:form({revision:String(plan.revision),fork_saved_script:'true'})});
      const result = await copy.json().catch(()=>({}));
      if (!copy.ok || !Number.isSafeInteger(result.plan_id) || !Number.isSafeInteger(result.revision))
        throw Error(result.detail || '기존 장면을 확인할 수 없습니다.');
      setAutoStage('수정된 대본의 음성과 자막을 합성하고 있습니다.');
      const compose = await fetch(`/video/ai/plans/${result.plan_id}/approve`, {method:'POST', credentials:'same-origin',
        redirect:'manual', body:form({revision:String(result.revision), approved:'true', automatic_preview:'true'})});
      if (!compose.ok && compose.type !== 'opaqueredirect' && ![302,303].includes(compose.status)) {
        const data = await compose.json().catch(()=>({}));
        throw Error(data.detail || '합성 요청을 확인하세요.');
      }
      await c.load();
    } catch (error) {
      setAutoStage('재합성을 시작하지 못했습니다. 기존 작업과 상태를 확인하세요.');
      c.setNotice(error instanceof Error ? error.message : '재합성 상태를 확인하세요.');
      await c.load();
    } finally { setBusy(false); }
  }
  async function save() {
    if (!draft || !editor || !c.view || busy) return;
    setBusy(true);
    try {
      const a = actions.find((a) => a.id === "intelligence_edit")!;
      await submitOriginal(
        a,
        {
          draft_id: draft.id,
          revision: Number(editorVersion.current.split("-").at(-1)),
          content: JSON.stringify(editor),
        },
        c.view,
        {},
      );
      sessionStorage.removeItem(editorVersion.current);
      setDirty(false);
      c.setNotice("대본을 저장했습니다.");
      await c.load();
    } catch (e) {
      c.setNotice(
        e instanceof Error ? e.message : "저장 실패 · 편집 내용은 보존됩니다.",
      );
    } finally {
      setBusy(false);
    }
  }
  const scenes = Array.isArray(editor?.scenes) ? editor.scenes : [],
    previewUrl = !startingAuto.current && !(expected && expected.draftId === draft?.id) ? live?.mediaUrl : null;
  const voices: Record<string, string> = {
    "offline-silence": "무음 · 로컬 검증",
  };
  for (const x of c.view?.catalog.voices ?? [])
    if (x.id) voices[x.id] = x.label ?? x.id;
  if (c.view?.catalog.ttsVoice) voices[c.view.catalog.ttsVoice] = "저장한 음성";
  const extraImages = scenes.map((_: Item, i: number) =>
    visual === "card" ? "__card__" : (imagePaths[i] ?? ""),
  );
  return (
    <>
      <div className="core-shorts">
        <Panel
          title="분석된 뉴스 TOP 3"
          tools={
            <div className="core-top3-header-tools">
              {" "}
              <span className="core-muted">
                저장된 분석 #{c.context?.selection?.id ?? "—"} ·{" "}
                {c.context?.selection?.provider ?? "분석 대기"} · 순위와 출처를
                그대로 연결합니다.
              </span>{" "}
              <button onClick={() => onNavigate("news")}>
                뉴스 스튜디오 <ChevronRight size={14} />
              </button>
            </div>
          }
        >
          {c.context?.blockedReason && (
            <p className="core-warning">{c.context.blockedReason}</p>
          )}
          <div className="core-news-top3">
            {rows.map((x: Item) => (
              <RankedNewsCard key={x.rank} item={x} selected={rank === x.rank} onSelect={choose}/>
            ))}
            {!rows.length && (
              <Empty>완료된 TOP 3 분석을 뉴스 스튜디오에서 선택하세요.</Empty>
            )}
          </div>
        </Panel>
        <div className="core-short-work">
          <Panel
            title="AI 대본 생성 · 편집"
            className="core-script"
            tools={
              <span className="core-tag">
                {draft
                  ? `저장 버전 ${draft.revision}${dirty ? " · 편집 중" : ""}`
                  : "뉴스 선택 후 생성"}
              </span>
            }
          >
            <div
              className="core-actions core-script-modes"
              aria-label="대본 작업"
            >
              <button type="button" className="primary" disabled={busy || !chosen || !!c.context?.selection?.stale || !modelReady || voice === 'offline-silence' || voice !== c.view?.formDefaults?.video_render?.voice || (voice === 'elevenlabs' && !voiceReady)} onClick={() => void startAutomatic()}>
                <Sparkles size={16}/> 뉴스 쇼츠 자동 제작
              </button>
              <ActionButton
                c={c}
                id="curation_generate"
                context={{
                  analysis_id: c.context?.selection?.id,
                  __newsSelection: {article:chosen, selection:c.context?.selection},
                  rank,
                  duration: Number(duration),
                }}
                disabled={!chosen || !!c.context?.selection?.stale}
                primary
              >
                <Sparkles size={16} />
                AI 대본 생성
              </ActionButton>
              <button
                aria-pressed={scriptView === "edit"}
                onClick={() => setScriptView("edit")}
              >
                대본 편집
              </button>
              <button
                aria-pressed={scriptView === "saved"}
                disabled={!draft}
                onClick={() => setScriptView("saved")}
              >
                저장된 대본
              </button>
            </div>
            {chosen && <a href={`/news/script-repair/list?analysis_id=${c.context?.selection?.id}&rank=${rank}`}>실패한 대본 확인·수정</a>}
            <p className="core-muted">자동 제작은 선택한 기사를 대본·영상 공급사에 전송하고 설정된 작업 한도에 따라 유료로 진행합니다.</p>
            {voice !== c.view?.formDefaults?.video_render?.voice && <p className="core-muted">자동 제작에는 설정에 저장된 음성을 사용합니다. 음성 설정을 저장해 주세요.</p>}
            {autoStage && (busy || !['composed', 'compose_failed'].includes(planStatus)) && <p role="status" aria-live="polite">{autoStage}</p>}
            {scriptView === "saved" && draft ? (
              <div className="core-saved-script" aria-label="저장된 대본 읽기">
                <h3>{draft.content?.title}</h3>
                <small>
                  저장 버전 {draft.revision} · 현재 편집 내용과 별도
                </small>
                {(draft.content?.scenes ?? []).map((s: Item, i: number) => (
                  <p key={i}>
                    <strong>
                      장면 {i + 1} · {s.seconds}초
                    </strong>
                    <br />
                    {s.narration}
                  </p>
                ))}
              </div>
            ) : draft && editor ? (
              <>
                <label>
                  대본 제목
                  <input
                    aria-label="대본 제목"
                    value={editor.title ?? ""}
                    onChange={(e) =>
                      update({ ...editor, title: e.target.value })
                    }
                  />
                </label>
                <div className="core-script-scroll">
                  {scenes.map((s: Item, i: number) => (
                    <label
                      key={i}
                      className={scene === i ? "active-script" : ""}
                    >
                      <span>
                        장면 {i + 1} · {s.seconds}초
                      </span>
                      <textarea
                        aria-label={`장면 ${i + 1} 대본`}
                        value={s.narration ?? ""}
                        onFocus={() => setScene(i)}
                        onChange={(e) =>
                          update({
                            ...editor,
                            scenes: scenes.map((x: Item, j: number) =>
                              i === j ? { ...x, narration: e.target.value } : x,
                            ),
                          })
                        }
                      />
                    </label>
                  ))}
                </div>
                <div className="core-actions">
                  <button
                    disabled={!dirty || busy || !c.view?.commandsAvailable}
                    onClick={() => void save()}
                  >
                    <Save size={15} />
                    대본 저장
                  </button>
                  <State value={draft.review_status} />
                </div>
              </>
            ) : (
              <Empty>
                {chosen
                  ? "선택 기사와 기존 분석을 사용해 대본을 생성하세요."
                  : "먼저 TOP 3 뉴스를 선택하세요."}
              </Empty>
            )}
            <section className="news-production-settings"><h3>음성 · 영상 설정</h3>
              <div className="core-options">
                <details className="news-settings-detail"><summary><span aria-hidden="true">⚙</span> {voice === 'elevenlabs' ? 'ElevenLabs 음성' : '선택한 음성'} · {visual === 'ai' ? (selectedModelInfo?.label ?? 'AI 영상') : '기본 영상'} · {duration}초 <small>설정 변경</small></summary>
                <Select
                  label="음성"
                  value={voice}
                  onChange={setVoice}
                  options={voices}
                />
                {voice==="elevenlabs"?<ElevenVoicePicker c={c} onReady={setVoiceReady}/>:<VoicePreview c={c} voice={voice}/>}
                <Select
                  label="영상 방식"
                  value={visual}
                  onChange={setVisual}
                  options={{
                    card: "FFmpeg 기본 카드",
                    news: "FFmpeg · 뉴스 이미지 자동 연결",
                    ai: "AI 장면 · 별도 견적",
                  }}
                />
                <div className="news-video-api-info" role="region" aria-label="영상 API 정보">
                  {visual==="ai"?<>
                    <strong>Higgsfield · AI 영상 API</strong>
                    <Select label="AI 영상 모델" value={modelReady ? selectedModel : ""}
                      onChange={setVideoModel} options={Object.fromEntries(videoModels.map(m =>
                        [m.path, m.label.includes(m.resolution) ? m.label : `${m.label} · ${m.resolution}`]))}/>
                    {selectedPreset && <small>장면 {selectedPreset.minSeconds}–{selectedPreset.maxSeconds}초 · 9:16 · 음성은 위에서 별도 선택</small>}
                    {selectedModelInfo?.priceKnown === false && <small>비용 미확정 · 생성 전 견적 필요</small>}
                    <ActionButton c={c} id="video_ai_save_model_route">영상 모델 등록</ActionButton>
                    {selectedPreset && <a href={selectedPreset.docsUrl} target="_blank" rel="noreferrer">공식 모델 정보</a>}
                    <a href="/studio/settings">모델·API 설정 관리</a>
                    {!modelReady && <small>등록된 모델을 선택하세요.</small>}
                  </>:<><strong>FFmpeg · 내 PC에서 합성</strong><small>{visual==="news"?"뉴스 이미지 자동 연결":"기본 카드 영상"} · 외부 영상 API 없음</small></>}
                </div>
                <p className="core-muted">대본 목표 · {duration}초 · 완성 길이는 실제 내레이션에 맞춤</p>
                <details><summary>길이·자막 직접 조정</summary>
                <fieldset className="core-choice-field">
                  <legend>영상 길이</legend>
                  <div>
                    {["15", "20", "25", "30", "45", "60"].map((v) => (
                      <button
                        key={v}
                        type="button"
                        aria-pressed={duration === v}
                        onClick={() => setDuration(v)}
                      >
                        {v}초
                      </button>
                    ))}
                  </div>
                </fieldset>
                <fieldset className="core-choice-field core-subtitle-choices">
                  <legend>자막 스타일</legend>
                  <div>
                    {[
                      ["48:1420", "기본"],
                      ["56:1320", "크게"],
                      ["40:1460", "작게"],
                    ].map(([v, label]) => (
                      <button
                        key={v}
                        type="button"
                        aria-pressed={subtitle === v}
                        onClick={() => setSubtitle(v)}
                      >
                        <span aria-hidden="true">A</span>
                        {label}
                      </button>
                    ))}
                  </div>
                </fieldset>
                </details>
                <p className="core-muted">
                  1080×1920 · 9:16
                  <br />
                  음성·소재 권한과 비용은 제작 전 다시 확인합니다.
                </p>
                <a href="/studio/settings">음성·Provider 설정</a>
                </details>
                {visual === "ai" && (
                  <ActionButton
                    c={c}
                    id="video_ai_create_plan"
                    context={{
                      draft_id: draft?.id,
                      duration: Number(duration),
                      mode: "full",
                      model_path: selectedModel,
                    }}
                    disabled={!draft || dirty || !modelReady}
                  >
                    AI 장면 계획 · 견적
                  </ActionButton>
                )}
              </div>
            </section>
          </Panel>
          <Panel
            title="영상 진행 · 미리보기"
            className="core-simple-video"
          >
            {plan && ['generating','composing','review','composed'].includes(planStatus) && <section className="news-video-progress" role="status" aria-live="polite">
              <strong>{planStatus === 'generating' ? 'AI 장면 생성 중' : planStatus === 'composing' ? '내레이션·자막과 영상 합성 중' : '장면 생성 결과'}</strong>
              {generatedScenes.length > 0 && <>
                <span>{generatedScenes.filter((s:Item)=>s.status==='ready').length}/{generatedScenes.length}개 장면 완료</span>
                <progress max={generatedScenes.length || 1} value={generatedScenes.filter((s:Item)=>s.status==='ready').length} />
                <div>{generatedScenes.map((s:Item)=><span key={s.id}>장면 {Number(s.position)+1} · {({ready:'완료',waiting:'대기',queued:'대기',in_progress:'생성 중',submitted:'생성 중',downloading:'받는 중',failed:'실패',unknown:'확인 필요'} as Record<string,string>)[s.status] ?? '처리 중'}</span>)}</div>
              </>}
              {planStatus === 'composing' && <span>완성 파일을 만드는 중입니다. 이 화면에서 자동으로 상태가 갱신됩니다.</span>}
            </section>}
            <div className="core-settings-preview">
                {visual === "ai" && plan && <div className="core-actions" aria-label="AI 영상 제작 진행">
                  <strong>AI 영상 · {({draft:'생성 준비', generating:'생성 중', review:'장면 검토', composing:'합성 중', composed:'합성 완료', compose_failed:'합성 실패'} as Record<string,string>)[planStatus] ?? planStatus}</strong>
                  {planStatus === 'draft' && <ActionButton c={c} id="video_ai_confirm" context={{plan_id:plan.id, revision:plan.revision, __extra:{automatic_preview:true}}}>견적 확인 · 자동 제작</ActionButton>}
                  {planStatus === 'generating' && <span>장면을 생성하고 있습니다.</span>}
                  {(planStatus === 'review' || planStatus === 'composed') && <>
                    {planStatus === 'composed' && planScenes.length > 0 && planScenes.every((s:Item)=>s.source === 'generated' && s.status === 'ready') &&
                      <button type="button" disabled={busy || dirty} onClick={()=>void recomposeSavedScript()}>수정한 대본으로 다시 합성</button>}
                    {planScenes.some((s:Item)=>s.source === 'generated' && s.status === 'planned') &&
                      <ActionButton c={c} id="video_ai_confirm" context={{plan_id:plan.id, revision:plan.revision, __extra:{automatic_preview:true}}}>견적 확인 · 자동 제작</ActionButton>}
                    {planStatus === 'review' && !planScenes.some((s:Item)=>s.source === 'generated' && s.status === 'planned') && <>
                      <ActionButton c={c} id="video_ai_review" context={{plan_id:plan.id, revision:plan.revision}}>장면 검토</ActionButton>
                      <ActionButton c={c} id="video_ai_approve" context={{plan_id:plan.id, revision:plan.revision}}>최종 영상 합성</ActionButton>
                    </>}
                  </>}
                  {planStatus === 'composing' && <span>최종 영상을 합성하고 있습니다.</span>}
                </div>}
              {live?.delayed && <span role="status">진행 상태를 다시 확인하고 있습니다.</span>}
              {!live?.plan && live?.render && ['queued','running'].includes(live.render.status) && <span role="status">영상 합성 중 · {live.render.progress}%</span>}
              <Media key={previewUrl || 'pending'} url={previewUrl || undefined} />
            </div>
            <VideoCovers url={previewUrl}/>
          </Panel>
        </div>
        <div className="core-render-bar">
          <div>
            <Film size={23} />
            <span>
              <strong>영상 제작 및 저장</strong>
              <small>대본 저장 → 검토·권한 확인 → 합성 → 결과 검토</small>
            </span>
          </div>
          <ActionButton
            c={c}
            id="video_render"
            primary
            disabled={!draft || dirty || visual === "ai" || (voice==="elevenlabs"&&!voiceReady)}
            context={{
              draft_id: draft?.id,
              duration: Number(duration),
              voice,
              font_size: Number(subtitle.split(":")[0]),
              subtitle_y: Number(subtitle.split(":")[1]),
              __extra: { images: extraImages },
            }}
          >
            <Film size={17} />
            영상 제작 · 승인 확인
          </ActionButton>
        </div>
        <details className="core-advanced">
          <summary>
            <SlidersHorizontal size={15} />
            고급 장면 편집 · 기존 작업
          </summary>
          <div className="core-actions">
            <button
              disabled={!draft}
              onClick={() => {
                if (
                  dirty &&
                  !window.confirm(
                    "현재 편집은 임시 복원본으로 남기고 최신 저장본을 열까요?",
                  )
                )
                  return;
                editorVersion.current = key;
                setEditor(structuredClone(draft!.content));
                setDirty(false);
                c.setNotice(
                  "최신 저장본을 열었습니다. 이전 편집 복원본은 보존됩니다.",
                );
              }}
            >
              최신 저장본 다시 열기
            </button>
            <button
              disabled={!draft}
              onClick={() => {
                try {
                  const keys = Object.keys(sessionStorage)
                    .filter((k) => k.startsWith(`studio-script-${draft!.id}-`))
                    .sort(
                      (a, b) =>
                        Number(b.split("-").at(-1)) -
                        Number(a.split("-").at(-1)),
                    );
                  if (!keys.length) {
                    c.setNotice("이전 편집 복원본이 없습니다.");
                    return;
                  }
                  const value = JSON.parse(sessionStorage.getItem(keys[0])!);
                  if (!value || !Array.isArray(value.scenes)) throw Error();
                  editorVersion.current = keys[0];
                  setEditor(value);
                  setDirty(true);
                  c.setNotice(
                    "이전 편집과 당시 Revision을 복구했습니다. 최신본과 대조 후 저장하세요.",
                  );
                } catch {
                  c.setNotice("편집 복원본 형식을 확인하세요.");
                }
              }}
            >
              이전 버전 편집 복구
            </button>
          </div>
          {scenes.length > 0 && (
            <>
              <div className="core-timeline">
                {scenes.map((s: Item, i: number) => (
                  <button
                    key={i}
                    onClick={() => setScene(i)}
                    aria-pressed={scene === i}
                  >
                    <FileText size={17} />
                    <strong>장면 {i + 1}</strong>
                    <span>{s.caption || s.narration}</span>
                    <small>{s.seconds}초</small>
                  </button>
                ))}
              </div>
              <label>
                선택 장면 자막
                <input
                  value={scenes[scene]?.caption ?? ""}
                  onChange={(e) =>
                    update({
                      ...editor,
                      scenes: scenes.map((s: Item, i: number) =>
                        i === scene ? { ...s, caption: e.target.value } : s,
                      ),
                    })
                  }
                />
              </label>
              {visual === "news" && (
                <>
                  <label>
                    선택 장면 이미지
                    <select
                      aria-label="선택 장면 이미지"
                      value={imagePaths[scene] ?? ""}
                      onChange={(e) =>
                        setImagePaths({
                          ...imagePaths,
                          [scene]: e.target.value,
                        })
                      }
                    >
                      <option value="">뉴스 연결 이미지 자동 선택</option>
                      <option value="__card__">기본 이미지 카드</option>
                      {(c.view?.catalog.assets ?? []).map((name: string) => (
                        <option key={name} value={name}>
                          {name}
                        </option>
                      ))}
                    </select>
                  </label>
                  <p>
                    허용 저장소 안의 경로만 서버에서 검증합니다. 빈 경로는 기본
                    카드입니다.
                  </p>
                </>
              )}
            </>
          )}
          <div className="core-history">
            {c.list("drafts").map((d) => (
              <a key={d.id} href={`/studio/shorts?draft_id=${d.id}`}>
                대본 #{d.id} · {d.content?.title}
              </a>
            ))}
          </div>
          {c.list("plans").map((plan) => (
            <div key={plan.id} className="core-actions">
              <strong>AI 계획 #{plan.id}</strong>
              <State value={plan.status} />
              {[
                "video_ai_save_scenes",
                "video_ai_confirm",
                "video_ai_review",
                "video_ai_approve",
              ].map((id) => (
                <ActionButton
                  key={id}
                  c={c}
                  id={id}
                  context={{ plan_id: plan.id, revision: plan.revision }}
                >
                  {" "}
                  {actions.find((a) => a.id === id)?.label}
                </ActionButton>
              ))}
              {c.list("scenes").filter(s => s.plan_id === plan.id && s.status === "failed" && s.error_code === "video_ai_clip_invalid").map(s => (
                <ActionButton key={'refetch-' + s.position} c={c} id="video_ai_refetch"
                  context={{plan_id:plan.id, revision:plan.revision, position:s.position}}>
                  장면 {Number(s.position) + 1} 결과 다시 받기
                </ActionButton>
              ))}
            </div>
          ))}
        </details>
      </div>
    </>
  );
}
