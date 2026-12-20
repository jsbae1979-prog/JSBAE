import { VideoCovers, useCoverName } from "../VideoCovers";
import TikTokDirect from "./TikTokDirect";
import { youtubeChannelName } from "./youtubeChannels";
import YouTubeImmediate from "./YouTubeImmediate";
import { metaRequest } from "./MetaAccounts";
import ImageVideoDelivery from "./ImageVideoDelivery";
import PublishingHistory from "./PublishingHistory";
import { PlatformChoice } from "./PlatformChoice";
import MetaPublishPanel from './MetaPublishPanel';
import PostingCopyReview from './PostingCopyReview';
import PublishingImage from './PublishingImage';
import { useEffect, useState } from "react";
import { Search, Send, CalendarDays } from "lucide-react";
import { safeMedia, type Item, type View } from "../contracts";
import {
  Panel,
  Empty,
  Badge,
  Media,
  Thumb,
  Action,
  Accounts,
  PlatformIcon,
  platforms,
  date,
  type Controller,
} from "./shared";

function publishingCategory(project: Item) {
  // TOP 3 feed items and saved article artwork both use the image publishing flow.
  if (project.kind === "image" && /^(feed|post):/.test(project.id)) return "news_image";
  return project.kind;
}

export default function Publishing({ c }: { c: Controller }) {
  const queryParams = new URLSearchParams(window.location.search);
  const characterLink = queryParams.get("project") ?? "";
  const requestedProject = queryParams.get("project_id") ?? (/^(?:character-studio:)?[a-f0-9]{32}$/.test(characterLink)
    ? "character-studio:" + characterLink.replace(/^character-studio:/,"") : "");
  const [id, setId] = useState(new URLSearchParams(window.location.search).get("draft_id") || (requestedProject ? "new" : "")),
    [query, setQuery] = useState(""),
    [type, setType] = useState("all"),
    [form, setForm] = useState<Item>({}),
    [targets, setTargets] = useState<string[]>([]),
    [time, setTime] = useState("");
  // The module supplies publishable candidates; historical drafts/results stay
  // in their own collections and never reintroduce hidden or unfinished media.
  const [receipts, setReceipts] = useState<Item[]>([]);
  const [refreshed,setRefreshed]=useState<{source:View;projects:Item[];pending:boolean}|null>(null);
  const catalog=refreshed&&refreshed.source===c.view?refreshed:null;
  const pendingCharacter=catalog?.pending??c.view?.characterStudioPending??false;
  useEffect(()=>{
    const source=c.view;
    if(source?.module!=="publishing")return;
    const abort=new AbortController();let loading=false;
    async function updateCandidates(){
      if(loading||document.hidden||!source)return;
      loading=true;
      try{
        const r=await fetch("/api/studio/modules/publishing",{cache:"no-store",credentials:"same-origin",signal:abort.signal});
        if(!r.ok)return;
        const data=await r.json();
        if(!abort.signal.aborted && data.module==="publishing" && Array.isArray(data.projects))
          setRefreshed({source,projects:data.projects,pending:data.characterStudioPending===true});
      }catch{ /* Keep the current selection and form on a transient read failure. */ }
      finally{loading=false;}
    }
    document.addEventListener("visibilitychange",updateCandidates);
    const timer=pendingCharacter?window.setInterval(updateCandidates,15000):undefined;
    return ()=>{abort.abort();window.clearInterval(timer);document.removeEventListener("visibilitychange",updateCandidates);};
  },[c.view,pendingCharacter]);
  const projects = (c.view?.module === "publishing" ? catalog?.projects??c.view.projects??[] : []).filter((x) =>
    !!safeMedia(x.mediaUrl) && (["character", "image_video"].includes(x.kind)
      ? x.technicalStatus === "completed" : x.technicalStatus === "success"));
  const visibleProjects = projects.map((project: Item): Item => ({...project, publishedPlatforms: Array.from(new Set([...(project.publishedPlatforms ?? []), ...receipts.filter(row => row.projectId === project.id).map(row => row.platform)]))})).filter((x: Item) =>
    (type === "all" || publishingCategory(x) === type) && String(x.title).includes(query));
  const drafts = c.list("drafts").filter((draft) =>
    visibleProjects.some((project: Item) => project.id === "news:" + draft.render_job_id));
  const scheduledFeeds = c.list("scheduledFeedDrafts");
  const scheduledCharacters = c.list("scheduledCharacterDrafts");
  const [projectId, setProjectId] = useState(requestedProject);
  const selectionMissing =
    (!!projectId && !visibleProjects.some((x: Item) => x.id === projectId)) ||
    (!!id && id !== "new" && !drafts.some((x) => String(x.id) === id));
  const selected = selectionMissing || id === "new"
    ? undefined : (drafts.find((x) => String(x.id) === id) ?? drafts[0]);
  const project = selectionMissing ? undefined : (
    visibleProjects.find((x: Item) => x.id === (projectId || "news:" + selected?.render_job_id)) ?? visibleProjects[0]);
  useEffect(()=>{if(project&&!projectId&&!selected)setProjectId(project.id);},[project?.id,projectId,selected?.id]);
  useEffect(() => {
    if (!selectionMissing || c.view?.module !== "publishing") return;
    setId("new"); setProjectId(""); setForm({});
    setTargets([]); setTime("");
  }, [selectionMissing, c.view?.module]);
  useEffect(() => {
    const next = selected
      ? {
          draft_id: selected.id,
          revision: selected.revision,
          title: selected.title,
          description: selected.description,
          hashtags: Array.isArray(selected.hashtags)
            ? selected.hashtags.map((tag: string) => "#" + tag.replace(/^#+/, "")).join(" ")
            : selected.hashtags,
          platform: selected.platform,
          account_id: selected.account_id,
        }
      : {};
    setForm((old) =>
      old.draft_id !== next.draft_id ||
      (old.title === next.title &&
        old.description === next.description &&
        old.hashtags === next.hashtags)
        ? next
        : old,
    );
    if (selected) setProjectId("news:" + selected.render_job_id);
  }, [selected?.id, selected?.revision]);
  const [meta, setMeta] = useState<Item[] | null>(null);
  const [metaError, setMetaError] = useState(false);
  useEffect(() => {
    let current = true;
    metaRequest("status", c.view?.csrfToken ?? "").then(data => {if(current) setMeta(data.accounts ?? []);})
      .catch(() => {if(current) setMetaError(true);});
    return () => { current = false; };
  }, [c.view?.csrfToken]);
  const [youtubeChoice,setYoutubeChoice] = useState({project:"",account:""});
  const youtubeReady = (a:Item)=>a.status==="connected" && !!a.api_ready && !a.expired;
  const youtubeChannels = c.list("accounts").filter(a=>a.platform==="youtube" && (a.channel_id || youtubeReady(a)));
  const choice = youtubeChoice.project===project?.id ? youtubeChoice.account : "";
  const youtubeChannel = youtubeChannels.find(a=>youtubeReady(a) && (choice?String(a.id)===choice:youtubeChannels.length===1));
  const selectedMeta = targets[0] === "instagram" || targets[0] === "facebook";
  const renderedVideo = project?.kind === "news" || project?.kind === "trend";
  const localVideo = project?.kind === "character" || project?.kind === "image_video";
  const studioCharacter = project?.kind === "character" && /^character-studio:[a-f0-9]{32}$/.test(project.id);
  const availablePlatforms = project ? platforms
    .filter(p => project.kind === "image" ? p.id === "instagram" : renderedVideo || localVideo)
    .map(p => ({ ...p, label: p.id === "instagram" ? (project.kind === "image" ? "Instagram 피드" : "Instagram Reels") : p.label })) : [];
  useEffect(()=>{setTargets([]);},[project?.id]);
  const cohorts = c
    .list("cohorts")
    .filter(
      (x) =>
        renderedVideo && "news:" + x.render_job_id === project?.id,
    );
  const normalizedTags = (tags: string | string[] = "") => (Array.isArray(tags) ? tags : (tags ?? "").split(/\s+/)).map(tag => tag.replace(/^#+/, "")).filter(Boolean).join(" ");
  const cover=useCoverName(project);
  const cohort = cohorts.find(row => {
    const copy = row.metadata;
    const approved = row.targets ?? [];
    if (!copy || approved.length !== 1 || row.locked) return false;
    const target = approved[0];
    if(target.platform==="youtube" && (copy.thumbnail??"")!==cover) return false;
    if(target.platform==="youtube" && (!youtubeChannel || String(target.account_id)!==String(youtubeChannel.id))) return false;
    const sameTarget = targets.length ? targets[0] === target.platform : selected?.platform === target.platform;
    return sameTarget && (!selected || String(target.draft_id) === String(selected.id)) &&
      copy.title === (form.title ?? project?.title ?? "") && copy.description === (form.description ?? "") &&
      normalizedTags(copy.hashtags) === normalizedTags(form.hashtags);
  });
  function selectProject(x: Item) {
    if(project?.id===x.id)return;
    const matching = drafts.find((d) => "news:" + d.render_job_id === x.id);
    setId(matching ? String(matching.id) : "new");
    setProjectId(x.id);
    if (!matching) setForm({ title: x.title, description: "", hashtags: "" });
   
  }
  const context = {
    ...form,
    render_job_id:
      renderedVideo ? String(project!.id).split(":")[1] : undefined,
    target: targets[0],
    ...Object.fromEntries(targets.flatMap(p => {
      if(p==="youtube") return youtubeChannel ? [["youtube_account",youtubeChannel.id]] : [];
      const accounts = c.list("accounts").filter(a => a.platform === p && a.status === "connected");
      return accounts.length === 1 ? [[p + "_account", accounts[0].id]] : [];
    })),
    youtube_category_id: "22",
    content_reviewed: false,
    copyright_confirmed: false,
    sources_confirmed: false,
  };
  function update(k: string, v: string) {
    setForm((x) => ({ ...x, [k]: v }));
  }
  return (
    <>
      {scheduledCharacters.length > 0 && (
        <Panel title="자동 제작 캐릭터 쇼츠 · 게시 초안">
          <p className="mg-muted">예약 제작이 완료되어 게시 초안으로 보관했습니다.</p>
          <div className="mg-publish-list">
            {scheduledCharacters.map((draft) => (
              <a key={draft.id} href={`/studio/publishing?project_id=${encodeURIComponent(String(draft.projectId))}`}>
                <span><strong>{draft.title}</strong><small>{draft.platform} · 게시 초안 · {date(draft.createdAt)}</small></span>
              </a>
            ))}
          </div>
        </Panel>
      )}
      {scheduledFeeds.length > 0 && (
        <Panel title="자동 제작 이미지 · 검토 대기">
          <p className="mg-muted">아직 게시되지 않았습니다. 이미지를 열어 내용과 출처를 확인하세요.</p>
          <div className="mg-publish-list">
            {scheduledFeeds.map((draft) => (
              <a key={draft.id} href={`/studio/images?mode=top3&batch_id=${draft.batchId}&rank=${draft.rank}`}>
                {safeMedia(draft.mediaUrl) && <img src={safeMedia(draft.mediaUrl) ?? undefined} alt="" width="52" />}
                <span><strong>{draft.title}</strong><small>{draft.platform} · 검토 대기 · {date(draft.createdAt)}</small></span>
              </a>
            ))}
          </div>
        </Panel>
      )}
      <ol className="mg-publish-steps">
        {[
          "콘텐츠 선택",
          "게시 설정",
          "미리보기 및 검토",
          "예약 또는 최종 승인",
          "결과 확인",
        ].map((t, i) => (
          <li key={t}>
            <b>{i + 1}</b>
            <span>
              {t}
              <small>
                {
                  [
                    "저장된 콘텐츠에서 선택",
                    "플랫폼 및 옵션 설정",
                    "내용·권한·출처 확인",
                    "별도 사용자 승인 필요",
                    "결과 불명 재전송 금지",
                  ][i]
                }
              </small>
            </span>
          </li>
        ))}
      </ol>
      <div className="mg-publishing-grid">
        <Panel title="콘텐츠 선택" className="mg-publish-content">
          <label className="mg-search">
            <Search size={16} />
            <input
              aria-label="게시 콘텐츠 검색"
              placeholder="제목으로 검색"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </label>
          <div className="mg-tabs">
            {[
              ["all", "전체"],
              ["news", "뉴스 쇼츠"],
              ["trend", "트렌드 쇼츠"],
              ["character", "캐릭터 쇼츠"],
              ["image_video", "이미지 영상"],
              ["news_image", "뉴스 이미지"],
              ["image", "이미지"],
            ].map(([v, t]) => (
              <button
                key={v}
                aria-selected={type === v}
                onClick={() => setType(v)}
              >
                {t}
              </button>
            ))}
          </div>
          <div className="mg-publish-list">
            {visibleProjects.map((x: Item) => (
                <button
                  key={x.id}
                  aria-pressed={project?.id === x.id}
                  onClick={() => selectProject(x)}
                >
                  <Thumb item={x} />
                  <span>
                    <strong>{x.title}</strong>
                    <small>{date(x.updatedAt)}</small>
                    <Badge value={x.technicalStatus} />
                    {!!x.publishedPlatforms?.length && <small>게시 완료 · {x.publishedPlatforms.map((v: string) => ({instagram:"Instagram",youtube:"YouTube",facebook:"Facebook",tiktok:"TikTok"}[v] ?? v)).join(" · ")}</small>}
                  </span>
                </button>
              ))}
          </div>
          {pendingCharacter && type==="character" && <small role="status">캐릭터 쇼츠 제작 중 · 완성되면 목록에 추가됩니다.</small>}
          {!visibleProjects.length && !(pendingCharacter&&type==="character") && <Empty>현재 조건에 맞는 게시용 콘텐츠가 없습니다.</Empty>}
        </Panel>
        <Panel title="콘텐츠 미리보기 및 편집" className="mg-publish-editor">
          {project ? <div className={"mg-publish-edit-grid" + (project.kind === "image" ? " mg-publish-image-grid" : "")}>
            {project.kind === "image"
              ? <PublishingImage key={project.id} url={project.mediaUrl} title={String(form.title ?? project.title ?? "이미지")} />
              : <div className="nf-cover-column">
                  <Media url={project.mediaUrl} />
                  <VideoCovers url={project.mediaUrl}/>
                  <small>게시·예약할 때 선택한 대표 썸네일을 YouTube 영상 처리 후 적용합니다.</small>
                </div>}
            <div>
              <label>
                제목
                <input
                  aria-label="게시 제목"
                  value={form.title ?? project?.title ?? ""}
                  onChange={(e) => update("title", e.target.value)}
                  maxLength={100}
                />
              </label>
              <label>
                설명
                <textarea
                  aria-label="게시 설명"
                  value={form.description ?? ""}
                  onChange={(e) => update("description", e.target.value)}
                />
              </label>
              <label>
                해시태그
                <textarea
                  aria-label="게시 해시태그"
                  value={form.hashtags ?? ""}
                  onChange={(e) => update("hashtags", e.target.value)}
                />
              </label>
              {project && <PostingCopyReview key={project.id} project={project} form={form} setForm={setForm} csrf={c.view?.csrfToken??""} targets={targets}/> }

            </div>
          </div> : <Empty>왼쪽에서 게시할 콘텐츠를 선택하세요.</Empty>}
        </Panel>
        <aside className="mg-publish-right">
          {(project?.kind === "image_video" || studioCharacter) && <ImageVideoDelivery key={project.id} project={project} form={form} selectTarget={p=>setTargets([p])} csrf={c.view?.csrfToken??""}/>}
          {(renderedVideo || (project?.kind === "character" && !studioCharacter)) && <Panel title="게시 플랫폼">
            <div className="mg-publish-platforms">
              {availablePlatforms.map((p) => (
                <PlatformChoice key={p.id} c={c} meta={meta} metaError={metaError} platform={p.id} label={p.label}
                  checked={targets.includes(p.id)}
                  onChange={() => setTargets([p.id])} />
              ))}
            </div>
            {renderedVideo && targets.length > 0 && !selectedMeta && targets[0] !== "youtube" && targets[0] !== "tiktok" && !cohort ? <Action
              c={c}
              id="unified_publishing_review"
              context={context}
              disabled={!context.render_job_id || !targets.length}
              primary
            >
              선택 플랫폼 게시 검토
            </Action> : null}
          </Panel>}
          {renderedVideo && targets[0] !== "tiktok" && !selectedMeta && <Panel title="게시 일정">
            {targets[0]==="youtube" && (youtubeChannels.length ? <label>게시할 YouTube 채널<select value={youtubeChannel?.id??""} onChange={e=>setYoutubeChoice({project:project!.id,account:e.target.value})}><option value="">채널 선택</option>{youtubeChannels.map(a=><option key={a.id} value={a.id} disabled={!youtubeReady(a)}>{youtubeChannelName(a)}{youtubeReady(a)?"":" · 재연결 필요"}</option>)}</select></label> : <a href="/studio/settings?tab=accounts&platform=youtube">YouTube 채널 연결</a>)}
            {targets[0]==="youtube" && youtubeChannels.filter(a=>!youtubeReady(a)).map(a=><a key={a.id} href="/studio/settings?tab=accounts&platform=youtube">{youtubeChannelName(a)} 다시 연결</a>)}
            <details><summary>예약 게시</summary>
            {targets[0]==="youtube" && !cohort?.can_execute && <Action c={c} id="unified_publishing_review" context={context} disabled={!youtubeChannel}>예약용 게시 검토</Action>}
            <label>
              예약 일시
              <input
                aria-label="게시 예약 일시"
                type="datetime-local"
                value={time}
                onChange={(e) => setTime(e.target.value)}
              />
            </label>
            <Action
              c={c}
              id="social_schedule"
              context={{
                cohort_id: cohort?.id,
                due: time
                  ? (time.length === 16 ? time + ":00" : time) + "+09:00"
                  : "",
              }}
              disabled={!cohort || !time}
            >
              <CalendarDays size={16} /> 예약 저장
            </Action></details>
            {targets[0] === "youtube" ? <YouTubeImmediate key={project!.id+":"+(youtubeChannel?.id??"")} project={project!} form={form} channel={youtubeChannel} csrf={c.view?.csrfToken ?? ""}/> : <>
            <Action
              c={c}
              id="unified_publishing_execute"
              context={{
                cohort_id: cohort?.id,
                approval_token: cohort?.approval_token,
              }}
              disabled={!cohort?.can_execute}
              primary
            >
              <Send size={16} />
              바로 게시
            </Action>
            {!cohort && <small>플랫폼을 선택하고 게시 내용을 검토하세요.</small>}
            </>}
          </Panel>}
          {project && !renderedVideo && !localVideo && <MetaPublishPanel image key={project.id} csrf={c.view?.csrfToken??""} contentId={project.id} caption={[form.title??project.title,form.description,form.hashtags].filter(Boolean).join("\n\n")} />}
          {project && selectedMeta && (renderedVideo || (project.kind === "character" && !studioCharacter)) &&
            <MetaPublishPanel key={project.id+targets[0]} platformFilter={targets[0]} csrf={c.view?.csrfToken??""} contentId={project.id}
              caption={[form.title??project.title,form.description,form.hashtags].filter(Boolean).join("\n\n")} />}
          {project && targets[0]==="tiktok" && (renderedVideo || localVideo) && <TikTokDirect key={project.id}
            project={project.id} caption={[form.title??project.title,form.description,form.hashtags].filter(Boolean).join("\n\n")} csrf={c.view?.csrfToken??""}/>}
        </aside>
      </div>
      <PublishingHistory section="published" embedded refreshKey={c.view} onRecords={setReceipts} />
      <Panel title="게시 작업 · 예약 기록">
        <div className="mg-table-scroll">
          <table>
            <thead>
              <tr>
                <th>콘텐츠 / 기록</th>
                <th>플랫폼</th>
                <th>예약 일정</th>
                <th>상태</th>
                <th>결과·오류</th>
              </tr>
            </thead>
            <tbody>
              {c.list("jobs").map((x) => (
                <tr key={x.id}>
                  <td>
                    게시 #{x.id} · 초안 #{x.draft_id}
                  </td>
                  <td>{x.platform}</td>
                  <td>기록 시각 · {date(x.created_at)}</td>
                  <td>
                    <Badge value={x.status} />
                  </td>
                  <td>{x.message}</td>
                </tr>
              ))}
              {c.list("calendar").map((x) => (
                <tr key={"schedule-" + x.id}>
                  <td>게시 예약 #{x.id}</td>
                  <td>검토 대상별 분리</td>
                  <td>{date(x.due_at)}</td>
                  <td>
                    <Badge value={x.status} />
                  </td>
                  <td>
                    <Action
                      c={c}
                      id="social_cancel"
                      context={{ identifier: x.id, revision: x.revision }}
                    >
                      예약 취소 검토
                    </Action>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!c.list("jobs").length && !c.list("calendar").length && (
          <Empty>표시할 게시 작업이나 예약이 없습니다.</Empty>
        )}
        <details>
          <summary>
            단일 피드 이미지 전달 기록 · {c.list("deliveries").length}개
          </summary>
          {c.list("deliveries").map((x) => (
            <p key={x.id}>
              이미지 #{x.post_id} · 계정 #{x.account_id}{" "}
              <Badge value={x.status} />
            </p>
          ))}
        </details>
      </Panel>
    </>
  );
}
