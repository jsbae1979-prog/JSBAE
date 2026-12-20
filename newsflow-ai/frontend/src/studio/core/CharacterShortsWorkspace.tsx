import {useEffect, useRef, useState} from "react";
import {BookOpen, CircleAlert, CircleCheck, Clapperboard, Clock, Download, Film, FolderOpen, LoaderCircle, Pause, Play, Plus, RefreshCw, Trash2, Users, X} from "lucide-react";
import {safeMedia} from "../contracts";
import "./character-workspace.css";
import {reactionArt} from "./reactionLibrary";
import SynopsisAssistant, {type StoryBrief} from "./SynopsisAssistant";
import {genres, manualSuggestion, resolveStory, type Genre, type Suggestion} from "./storyPreferences";
import {ChevronDown, Layers, Drama, Heart, Coffee, Compass, Zap, WandSparkles, HeartHandshake,
        Search, Ghost, Leaf, Shuffle, Lightbulb} from "lucide-react";

const genreIcons = {auto:Clapperboard, comedy:Drama, heartwarming:HeartHandshake, daily:Coffee,
  adventure:Compass, action:Zap, fantasy:WandSparkles, romance:Heart, mystery:Search, horror:Ghost,
  healing:Leaf, twist:Shuffle, lesson:Lightbulb};

const root = "/api/character-studio";
const castingModes = {auto:"이야기에 맞게",human:"사람",animal:"동물",plant:"식물",random:"무작위"} as const;
type CastingMode = keyof typeof castingModes;
const expressionTones={auto:"이야기에 맞게",playful:"발랄·장난기"} as const;
type ExpressionTone=keyof typeof expressionTones;
const directingStyles = {
  auto: {label:"AI 자동 추천", short:"AI 자동 추천", icon:WandSparkles, hint:"Claude가 줄거리와 장르, 영상 길이, 배역을 보고 대본에 맞는 연출을 고릅니다."},
  standard: {label:"일반적인 연출", short:"일반", icon:Clapperboard, hint:"행동의 원인과 결과가 잘 보이도록 자연스러운 호흡으로 전개합니다."},
  dynamic: {label:"빠르고 역동적인 연출", short:"빠르고 역동적", icon:Zap, hint:"이동을 따라가며 사건이 바뀔 때 빠르게 구도를 전환합니다."},
  slapstick: {label:"과장된 슬랩스틱 코미디", short:"슬랩스틱 코미디", icon:Drama, hint:"과장된 표정과 몸짓으로 웃음을 주고, 반전 직전에 잠깐 뜸을 들입니다."},
  cinematic: {label:"시네마틱 영화 연출", short:"시네마틱", icon:Film, hint:"넓은 공간과 인물의 표정을 번갈아 보여 주며 긴장감을 쌓습니다."},
  gentle: {label:"잔잔하고 감성적인 연출", short:"잔잔한 감성", icon:Heart, hint:"시선과 작은 몸짓이 전하는 감정을 여유 있게 보여 줍니다."},
} as const;
type DirectingStyle=keyof typeof directingStyles;
const productionModes = {
  auto: {label:"AI 자율 연출",icon:WandSparkles,hint:"전체 스토리를 바탕으로 영상 AI가 장면과 카메라를 자유롭게 연출합니다."},
  storyboard: {label:"스토리보드 연출",icon:Layers,hint:"AI가 장면별 스토리보드를 설계하고 그 구성에 따라 영상을 제작합니다."},
  precise: {label:"정밀 연출",icon:Clapperboard,hint:"캐릭터 행동, 표정, 카메라, 시간, 음향을 구체적으로 설계합니다."},
} as const;
type ProductionMode=keyof typeof productionModes;
const shootingModes={image:"대본과 시작 이미지 확인",script:"대본만 확인",auto:"전체 자동 제작",manual:"단계별 직접 확인"} as const;
type ReviewMode=keyof typeof shootingModes;
const reactionStyles={auto:"AI 자동 추천",off:"사용 안 함",soft:"은은한 표현",comic:"코믹한 표현",bold:"과장된 만화 표현"} as const;
const reactionDesigns={auto:"그림체에 맞게",volume:"입체형",ink:"웹툰형",pop:"슬랩스틱형"} as const;
type ReactionDesign=keyof typeof reactionDesigns;
type ReactionStyle=keyof typeof reactionStyles;
const markLabels:Record<string,string>={sleep:"졸음",alert:"놀람",sweat:"식은땀",wind:"바람선",speed:"속도선",glint:"반짝임",laugh:"웃음",question:"의문",anger:"분노",impact:"충돌",heart:"설렘",shock:"충격",dizzy:"어지러움",cloud:"먹구름",shade:"세로 음영",tremble:"동공지진",focus:"집중선",orbit:"회전 별",spirit:"영혼 탈출",spark:"전기",petals:"꽃잎 하트",dust:"먼지구름"};
const kling45 = "kling-video/v4.5-preview/image-to-video";
const standardLengths = [5,15,30,40,45,60,90,120,180];
const klingLengths = [...Array.from({length:43},(_,i)=>i+3), ...standardLengths.filter(n=>n>45)];
const klingModes = {draft:"480p 시안 검수 후 1080p 제작", direct:"1080p 바로 제작"} as const;
type KlingMode = keyof typeof klingModes;
const videoPhases = {draft:"480p 시안", final:"1080p 본편", direct:"1080p 바로 제작"} as const;
const musicSources = {post:"편집할 때 음악 추가", native:"장면과 함께 생성"} as const;
type MusicSource = keyof typeof musicSources;
type Action = "confirm-start" | "edit-start" | "start" | "approve-script" | "pause" | "resume" | "regenerate" | "collect" | "save-edit" | "save-captions";
type EditRecipe = {scenes:{id:string;segments:unknown[]}[]; voices:unknown[]};
const directionFields = {start:"첫 화면",action:"장면 속 행동",end:"마지막 화면",positions:"인물과 소품 배치"} as const;
type DirectionField = keyof typeof directionFields;
const directionKeys = Object.keys(directionFields) as DirectionField[];
type Directions = Record<DirectionField,string>;
type SpeechSegment = {start:number; end:number; text:string; matched:boolean; planned_speaker?:string};
type ScriptScene = {id:string; place:string; seconds?:number; action:string; transition?:string;
  sound?:string; audio_cue?:string; music?:string; directed_effect?:{effect_id:string; start_seconds:number};
  dialogue:{speaker:string;kind?:string|null;text:string;emotion?:string;pace?:string}[]};
type Scene = {id: string; status: string; caption?: string; preview_url?: string; video_url?: string; quality_message?: string; seconds?: number; regeneration_scope?: string[]; can_reference_previous?: boolean; audio_mode?: string; speech_status?: string; speech_segments?:SpeechSegment[]; voice_continuity_status?: string;
  video_phase?:keyof typeof videoPhases; reference_recommended?:boolean; continuity_role?:"reference_image"|"first_frame"; previous_video_quote?:string};
type Project = {id: string; title: string; status: string; stage: string; message?: string;
  model?:string; kling_mode?:KlingMode|null;
  production_mode?:ProductionMode; story_summary?:string; key_events?:string[];
  boards?:{seconds:number;characters:string[];location:string;start:string;action:string;end:string;
    camera:string;sound:string;transition:string}[];
  directing_style?:DirectingStyle; resolved_directing_style?:DirectingStyle|null; direction_notes?:string[];
  single_video?:boolean; video_generations?:number; video_finalizations?:number;
  shot_timeline?:{id:string;scene_id:string;start:number;end:number;action:string;camera:string;direction?:string}[];
  publishing_copy?: {title:string;description:string;hashtags:string[]};
  story_cast?: string[];
  script_cast?: {name:string;role:string}[];
  story_outline?: {summary:string;hook:string;viewer_question:string;climax:string;ending:string;scenes:{id:string;event:string;emotion:string}[]};
  story_review?: {total:number;weights:Record<string,number>;scores:Record<string,number>;notes:string[];improvements:string[];warnings?:string[]};
  reaction_check?:{verified:number;adjusted:number;omitted:number;status:string};
  cover_version?:string;cover_selected?:"a"|"b";cover_urls?:Record<"a"|"b",string>;cover_pending?:boolean;cover_failed?:boolean;
  reaction_style?:ReactionStyle; reaction_design?:ReactionDesign;
  native_marks?:{requested:number;detected:boolean};
  reaction_marks?:{kind:string;start:number;duration:number;intensity?:number;track?:number[][];design?:ReactionDesign;sync?:string}[];
  review_mode?:ReviewMode; series_name?:string; series_cast?:Record<string,string>; visual_style?:string;
  approval_step?:{kind:"image"|"draft"|"editing";token:string;preview_url?:string;scene_id?:string};
  audience?:{platform:string;window:string[];values:Record<string,string>}[];
  run_started_at?:string; audio_timing?:{summary:string;events:{effect_target?:number;warning?:string}[]};
  script_review_required?:boolean; topic?:string; synopsis?:string; script_scenes?:ScriptScene[]; top_title_enabled?:boolean; output_has_top_title?:boolean|null;
  title_preference_revision?:number; title_for_next_edit?:boolean;
  can_delete?:boolean; delete_block_reason?:string;
  prior_claude_review?: {token:string; count:number; held_usd:string} | null;
  casting_mode?: CastingMode; new_character_kind?: CastingMode; new_character_description?:string; expression_tone?:ExpressionTone;
  genre?: Genre; secondary_genre?: Genre|null; applied_genre?: Genre|null; applied_secondary_genre?: Genre|null;
  dialogue_enabled?: boolean; subtitles_enabled?: boolean; music_enabled?: boolean|null; music_source?: MusicSource|null;
  cost_categories?:Record<string,{requests:number;exposure:number|string;usage:number|string;unresolved:number}>; retake_exposure_usd?:string; manual_interventions?:number|null;
  caption_urls?: Record<string,string>; caption_version?:string; caption_lines?: [number,number,string][];
  scenes: Scene[]; current_scene_id?: string; output_url?: string; estimate_usd?: number|string|null;
  actual_usd?: number|string|null; approved_usd?: number|string|null; available_actions: Action[];
  editable_start?: string|null;
  held_board?: {scene_id:string; number:number; source:string; asset:string; signature:string}|null;
  listen_clip?: {scene_id:string; number:number; sha256:string; clip:string}|null;
  estimate_note?: string; collection_notice?: string; music_remix_available?:boolean; previous_outputs?: {url:string; generation:number}[];
  rejected_draft_id?: number; rejected_frame?: "start"|"end"; revision_scenes?: ({id:string}&Directions)[];
  updated_at?: string; edit_suggestion?: EditRecipe; latest_edit?:EditRecipe; latest_edit_unreviewed?:string[]; usage_calculated_usd?: number|string|null;
  usage_calculated_count?: number; project_exposure_usd?: number|string|null; invoice_verified?: boolean};
type Member = {id: string; name: string; preview_url?: string; revision?:number};
type CastGroup = {series:string; name:string; cast:Record<string,string>};
type Summary = {suggestion_limit_usd?:string; csrfToken: string; library: Member[]; cast_groups?:CastGroup[]; series_styles?:Record<string,string>; models: {id: string; label: string; native_music?: boolean}[]; projects: Project[]};
type OldWork = {id: string; topic?: string; state?: string; mediaUrl?: string; trashed?: boolean;
  story?: {title?:string}; scenes?: {position: number; mediaUrl?:string; caption?:string}[]};
const labels: Record<string,string> = {
  awaiting_script_approval:"대본 확인 대기", script_review:"대본 확인", draft:"제작 준비", created:"제작 준비", ready:"제작 준비", running:"제작 중", queued:"순서 대기",
  plan:"이야기 연출", planning:"이야기 연출", director:"이야기 연출", casting:"캐릭터 구성", images:"이미지 제작",
  storyboard:"스토리보드", video:"장면 촬영", filming:"장면 촬영", generating:"장면 생성",
  polling:"영상 수신 중", collecting:"접수 영상 받는 중", quality:"장면 검수", editing:"최종 편집", audio:"음성 제작", compose:"최종 합성",
  composing:"최종 합성", complete:"완성", completed:"완성", succeeded:"완료", done:"완료", downloaded:"영상 저장",
  waiting:"대기", pending:"대기", paused:"일시정지", failed:"확인 필요", blocked:"확인 필요",
  planned:"촬영 대기", submitted:"공급사 접수", approved:"검수 완료", review:"검수 필요", error:"확인 필요",
  needs_confirmation:"공급사 결과 확인 필요", needs_review:"장면 검수 필요", draft_passed:"시안 검수 통과",
  unknown:"공급사 결과 확인 필요", outcome_unknown:"공급사 결과 확인 필요", approval_required:"비용 승인 대기",
};
function label(value?: string) {return value ? labels[value] ?? (/^[a-z_0-9-]+$/i.test(value) ? "처리 상태 확인" : value) : "대기";}
const approvedStates = new Set(["approved","completed","done","succeeded"]);
function phaseLabel(scene:Scene) {
  return scene.video_phase ? " · "+videoPhases[scene.video_phase] : "";
}
function clipName(single:boolean, index:number) {
  return single?"전체 영상":(index+1)+"번 장면";
}
function klingRequests(mode:KlingMode) {
  return mode==="draft"?"시안 생성 1회 + Claude 검수 통과 시 본편 확정 1회":"본편 생성 1회 · 별도 확정 없음";
}
function productionClips(project:Project|null) {
  // Until approval the server may still hold one planned row per script scene.
  if(project?.single_video && (project.scenes.length!==1 || project.status==="awaiting_script_approval"))return [];
  return project?.scenes??[];
}
function ProductionStatus({project, offline, savedFinal}:{project:Project;offline:boolean;savedFinal:boolean}) {
  const {status,stage}=project;
  const scenes=productionClips(project);
  const single=!!project.single_video;
  const running=status==="running" || status==="collecting";
  const needsAttention=["needs_review","needs_confirmation","error","failed","blocked","unknown","outcome_unknown"].includes(status);
  const [now,setNow]=useState(Date.now);
  useEffect(()=>{
    if(!running)return;
    const handle=window.setInterval(()=>setNow(Date.now()),1000);
    return ()=>window.clearInterval(handle);
  },[running]);
  const elapsed=Math.max(0,Math.floor((now-Date.parse(project.run_started_at||""))/1000));
  const phases=["대본","캐릭터","시작 화면","촬영","검수","합성","완료"];
  const phaseIndex=savedFinal?6:project.approval_step?.kind==="editing"?5:
    project.approval_step?.kind==="draft"?4:({plan:0,script_review:0,casting:1,storyboard:2,video:3,quality:4,editing:5,complete:6} as Record<string,number>)[stage];
  const review=scenes.findIndex(s=>s.status==="review" || s.status==="failed");
  const current=scenes.findIndex(s=>s.id===project.current_scene_id);
  const approved=savedFinal?scenes.length:scenes.filter(s=>approvedStates.has(s.status)).length;
  const received=scenes.filter(s=>s.status==="submitted").length;
  const Icon=offline||needsAttention?CircleAlert:running?LoaderCircle:savedFinal?CircleCheck:Clock;
  const mode=offline||needsAttention?"attention":running?"active":savedFinal?"done":"idle";
  let heading=label(status);
  if(offline) heading="상태 연결 확인 중";
  else if(project.approval_step) heading=({image:"시작 화면",draft:"시안",editing:"합성 전"})[project.approval_step.kind]+" 확인 대기";
  else if(status==="needs_review") heading=single?"전체 영상 검수 필요":review>=0?(review+1)+"번 장면 검수 필요":"장면 검수 필요";
  else if(status==="running") {
    const phase=scenes[current]?.video_phase;
    if(phase && ["video","quality"].includes(stage)) {
      const step=stage==="quality" ? (phase==="draft"?"Claude 검수":"검수") : "제작";
      heading=clipName(single,current)+" · "+(phase==="draft"?"480p 시안":"1080p 본편")+" "+step+" 중";
    } else if(stage==="video" && received && scenes.every(s=>s.status==="submitted" || approvedStates.has(s.status))) heading="촬영 결과 기다리는 중";
    else if(single) heading=label(stage).replace("장면","영상")+" 중";
    else heading=(current>=0 && ["video","quality","storyboard"].includes(stage)?(current+1)+"번 장면 · ":"")+label(stage)+" 중";
  } else if(savedFinal) heading="영상 제작 완료";
  return <div className="cw-production-status" data-mode={mode}>
    <div role="status" aria-live="polite" aria-atomic="true">
      <strong><Icon size={20} aria-hidden="true" className={running&&!offline?"cw-working-icon":""}/>{heading}</strong>
      {phaseIndex!=null&&<div className="cw-road" aria-label="제작 순서">{phases.map((name,i)=>
        <span key={name} aria-current={i===phaseIndex?"step":undefined}>{name}</span>)}</div>}
      {running&&!offline&&Number.isFinite(elapsed)&&<small>이번 실행 {Math.floor(elapsed/60)}분 {elapsed%60}초 · {received?"공급사 접수 완료":"작업 중"}</small>}
      {project.approved_usd!=null&&project.project_exposure_usd!=null&&<small>승인 {usd(project.approved_usd)} · 남은 한도 {usd(Math.max(0,Number(project.approved_usd)-Number(project.project_exposure_usd)))} (미확정액 차감)</small>}
      {offline?<small>마지막으로 확인한 상태 · {label(status)}</small>:needsAttention?<small>자동 제작이 멈췄습니다.</small>:null}
      {single?<><span>영상 1편{project.production_mode==="auto"?" · 장면 자율 구성":project.boards?.length?" · 스토리보드 "+project.boards.length+"장면":project.script_scenes?.length?" · 대본 "+project.script_scenes.length+"장면":""}
        {project.shot_timeline?.length?" · "+project.shot_timeline.length+"숏":""}</span>
        {project.kling_mode&&<small>시도당 유료 요청 · {klingRequests(project.kling_mode)}</small>}
        {project.video_generations!=null && project.video_finalizations!=null &&
          <span className="cw-video-count">누적 영상 요청 · 생성 {project.video_generations}회 · 본편 확정 {project.video_finalizations}회</span>}
      </>:scenes.length>0?<span>{approved}/{scenes.length}장면 완료{received>0?" · 공급사 접수 "+received+"장면":""}</span>
        :running&&<small>전체 장면 수를 정하고 있습니다.</small>}
    </div>
    {scenes.length>0 && <ol aria-label={single?"영상 진행 상황":"장면별 진행 상황"}>{scenes.map((scene,index)=>{
      const done=savedFinal||approvedStates.has(scene.status);
      const name=done?"완료":scene.status==="submitted"?"결과 대기":scene.status==="downloaded"?"영상 수신":label(scene.status);
      return <li key={scene.id} data-state={done?"done":scene.status}><a href={"#cw-scene-"+scene.id} aria-label={clipName(single,index)+" · "+name}><b>{single?"전체 영상":index+1}</b>{name}</a></li>;
    })}</ol>}
  </div>;
}
function usd(value?: number|string|null) {
  return value != null && value !== "" && Number.isFinite(Number(value))
    ? new Intl.NumberFormat("en-US",{style:"currency",currency:"USD",minimumFractionDigits:2,maximumFractionDigits:4}).format(Number(value))
    : "미확인";
}
function KlingOptions({mode, setMode, duration, production}:{mode:KlingMode; setMode:(mode:KlingMode)=>void; duration:string; production:ProductionMode}) {
  const seconds=Number(duration)||1;
  const single=seconds>=3 && seconds<=45;
  const draftRate=0.049, finalRate=0.197;
  return <fieldset className="cw-kling">
    <legend>영상 제작 방식</legend>
    {(["draft","direct"] as const).map(choice=><label key={choice}>
      <input type="radio" name="kling_mode" value={choice} checked={mode===choice} onChange={()=>setMode(choice)}/>
      <span>{klingModes[choice]}</span>
      <small>{choice==="draft"?"Claude 검수를 통과한 시안만 본편으로 제작합니다.":"시안을 건너뛰고 본편부터 제작합니다."}</small>
    </label>)}
    <div className="cw-kling-cost" aria-live="polite">
      <small>{duration&&!single
        ?production==="precise"?"45초를 넘으면 장면별로 나눠 촬영합니다.":duration+"초는 "+Math.ceil(seconds/45)+"개 클립으로 나눠 촬영합니다."
        :<>3~45초는 영상 1편으로 생성합니다. {production==="auto"?"영상 AI가 장면과 전환 시점을 정합니다.":production==="storyboard"?"장면 순서와 목표 시간을 전달합니다.":"시간대별 숏을 프롬프트로 지시합니다."} 재촬영은 영상 전체에 적용됩니다.</>}</small>
      {single&&<small>시도당 유료 요청 · {klingRequests(mode)}</small>}
      <b>{duration?duration+"초":"1초"} 기준 예상 영상비 {usd(seconds*(finalRate+(mode==="draft"?draftRate:0)))}</b>
      <small>{mode==="draft"&&"시안 "+usd(draftRate)+"/초 + "}본편 {usd(finalRate)}/초</small>
      <small>Claude·이미지 생성·재촬영 비용 별도</small>
    </div>
  </fieldset>;
}
function media(url?: string) {
  if (typeof url !== "string") return undefined;
  if (/^\/api\/character-studio\/projects\/[a-zA-Z0-9_-]+\/assets\/[a-zA-Z0-9_-]+(?:[.][a-zA-Z0-9_-]+)*$/.test(url)
    || /^\/image-studio\/assets\/studio-[0-9a-f]{64}\.png$/.test(url)) return url;
  return safeMedia(url) || undefined;
}
function SpeechEvidence({segments}: {segments:SpeechSegment[]}) {
  const matched = segments.filter(line=>line.matched).length;
  return <details open={matched < segments.length}>
    <summary>발화 검토 · 대본 일치 {matched} · 미확정 {segments.length-matched}</summary>
    {segments.map((line,index)=><p key={index}>
      <small>{line.start.toFixed(2)}–{line.end.toFixed(2)}초 · {line.matched?"대본 일치":"미확정"}
        {line.planned_speaker && " · 계획 화자 "+line.planned_speaker}</small><br/>{line.text}
    </p>)}
  </details>;
}

function StoryScript({project}:{project:Project}) {
  const scenes=project.script_scenes;
  const mode=project.production_mode??"precise";
  const boards=project.boards;
  const story=project.story_outline, review=project.story_review;
  const duration=scenes?.length && scenes.every(scene=>typeof scene.seconds==="number")
    ?scenes.reduce((seconds,scene)=>seconds+scene.seconds!,0):null;
  const effectNames:Record<string,string>={ding:"알림음",whoosh:"휙 지나가는 소리",pop:"톡 터지는 소리",boing:"튕기는 소리",record_scratch:"레코드 긁는 소리",cricket:"귀뚜라미 소리",sparkle:"반짝이는 소리",drum_hit:"드럼 소리"};
  const criteria:Record<string,string>={hook:"도입",clarity:"명확성",progression:"전개",emotion:"행동·감정",genre:"장르",originality:"독창성",payoff:"절정·결말",feasibility:"촬영 가능성"};
  const speechKinds:Record<string,string>={narration:"내레이션",inner_monologue:"속마음",offscreen_dialogue:"화면 밖",vocal_reaction:"반응음"};
  return <section className="cw-story" id="cw-story-script" aria-label="주제와 대본">
    <div className="cw-topic">{project.topic&&<><h3>제작 주제</h3><p>{project.topic}</p></>}
      <h3>줄거리</h3><p>{project.synopsis??"불러오는 중…"}</p></div>
    <section className="cw-direction-summary" aria-label="작품 연출">
      <h3>제작 모드 <span>{productionModes[mode].label}</span></h3>
      {project.directing_style && <h3>연출 스타일 <span>{project.directing_style==="auto" && project.resolved_directing_style && project.resolved_directing_style!=="auto" && "AI 추천 · "}
        {directingStyles[project.resolved_directing_style || project.directing_style]?.label}</span></h3>}
      {project.direction_notes?.map((note,i)=><p key={i}>{note}</p>)}
    </section>
    {project.story_summary && <section><h3>전체 이야기</h3><p>{project.story_summary}</p>
      {!!project.key_events?.length && <><h3>필수 사건</h3><ol>{project.key_events.map((event,i)=><li key={i}>{event}</li>)}</ol></>}
    </section>}
    {!!project.script_cast?.length && <section><h3>등장인물과 배역</h3><dl>{project.script_cast.map((member,i)=><div key={i}><dt>{member.name}</dt><dd>{member.role || "배역 기록 없음"}</dd></div>)}</dl></section>}
    {story && <details className="cw-options" open={project.status==="awaiting_script_approval"||undefined}><summary>스토리 설계·검토 보기</summary>
      <p>{story.summary}</p>
      {!project.script_cast?.length && !!project.story_cast?.length && <p>등장인물 · {project.story_cast.join(", ")}</p>}
      <dl><dt>도입</dt><dd>{story.hook}</dd><dt>시청자가 궁금해할 점</dt><dd>{story.viewer_question}</dd>
        <dt>절정</dt><dd>{story.climax}</dd><dt>결말</dt><dd>{story.ending}</dd></dl>
      <ol>{story.scenes.map(scene=><li key={scene.id}>{scene.event} · {scene.emotion}</li>)}</ol>
      {review && <><strong>제작 전 내부 평가 {review.total}/100</strong>
      <dl>{Object.entries(criteria).map(([key,name])=><div key={key}><dt>{name}</dt><dd>{review.scores[key]} / {review.weights[key]}</dd></div>)}</dl>
      {review.notes.map((text,i)=><p key={"n"+i}>{text}</p>)}
      {review.improvements.map((text,i)=><p key={"i"+i}>보완 · {text}</p>)}
      {review.warnings?.map((text,i)=><p key={"w"+i}>참고 · {text}</p>)}</>}
    </details>}
    {!!boards?.length && <section aria-label="스토리보드">
      <div className="cw-script-head"><h3><Layers size={16}/> 스토리보드</h3><small>{boards.length}장면</small></div>
      <ol className="cw-script">{boards.map((board,i)=><li key={i}>
        <div className="cw-scene-heading"><strong>장면 {i+1}</strong><span>{board.location}</span><small>{board.seconds}초</small></div>
        <p>{board.characters.join(" · ")}</p><p>{board.action}</p>
        <p>시작 · {board.start}</p><p>종료 · {board.end}</p>
        {board.camera&&<p>카메라 · {board.camera}</p>}{board.sound&&<p>음향 · {board.sound}</p>}
        {i>0&&board.transition&&<small>연결 · {board.transition}</small>}
      </li>)}</ol>
    </section>}
    <div className="cw-script-head"><h3><BookOpen size={16}/> {mode==="precise"?"장면 대본":"영상 대본"}</h3>
      {!!scenes?.length && <small>{scenes.length}{mode==="precise"?"장면":"클립"}{duration!=null&&" · 총 "+duration+"초"}{project.dialogue_enabled===false?" · 무대사":""}</small>}</div>
    {scenes?.length ? <ol className="cw-script">{scenes.map((scene,index)=><li key={scene.id}>
      <div className="cw-scene-heading"><strong>{mode==="precise"?"장면":"클립"} {index+1}</strong><span>{scene.place}</span>{scene.seconds!=null&&<small>{scene.seconds}초</small>}</div>
      {scene.action && <p>{scene.action}</p>}
      {index>0 && scene.transition==="continue" && <small>{index}→{index+1}번 장면 연속 동작 예정</small>}
      {scene.dialogue.length ? <dl>{scene.dialogue.map((line,i)=><div key={i}><dt>{line.speaker}
        {line.kind && speechKinds[line.kind] && line.speaker!==speechKinds[line.kind] && <small> · {speechKinds[line.kind]}</small>}</dt><dd>{line.text}</dd>
        {(line.emotion||line.pace) && <dd><small>{[line.emotion,line.pace].filter(Boolean).join(" · ")}</small></dd>}</div>)}</dl>
        : project.dialogue_enabled!==false && <small>대사 없음</small>}
      {scene.sound && <p>환경·행동음 · {scene.sound}</p>}
      {scene.audio_cue && <p>음향 연출 · {scene.audio_cue}</p>}
      {scene.directed_effect && <p>효과음 · {scene.directed_effect.start_seconds}초에 {effectNames[scene.directed_effect.effect_id]||scene.directed_effect.effect_id}</p>}
      {project.music_enabled!==false && scene.music && <p>음악 · {scene.music}</p>}
    </li>)}</ol> : <p className="cw-empty-script">{scenes ? "저장된 장면 대본이 없습니다." : "대본을 불러오는 중…"}</p>}
    {project.single_video && !!project.shot_timeline?.length && <section className="cw-timeline" aria-label="시간대별 숏">
      <div className="cw-script-head"><h3><Film size={16}/> 시간대별 숏</h3><small>{project.shot_timeline.length}숏 · 영상 1편</small></div>
      <p>프롬프트에 넣는 연출 지시입니다. 실제 영상의 전환 시점은 달라질 수 있습니다.</p>
      <ol className="cw-script">{project.shot_timeline.map((shot,index)=>{
        const sceneIndex=scenes?.findIndex(s=>s.id===shot.scene_id)??-1;
        return <li key={shot.id}>
          <div className="cw-scene-heading"><strong>{shot.start}–{shot.end}초</strong><span>숏 {index+1}</span>
            {sceneIndex>=0&&<small>대본 장면 {sceneIndex+1}</small>}</div>
          <p>{shot.action}</p>
          {shot.direction&&<p>연출 · {shot.direction}</p>}
          {shot.camera&&<small>카메라 · {shot.camera}</small>}
        </li>;
      })}</ol>
    </section>}
    {project.publishing_copy && <details className="cw-options"><summary>게시 제목·설명·해시태그</summary>
      <dl><dt>YouTube 게시 제목</dt><dd>{project.publishing_copy.title}</dd>
        <dt>설명</dt><dd>{project.publishing_copy.description}</dd>
        <dt>해시태그</dt><dd>{project.publishing_copy.hashtags.join(" ")}</dd></dl>
    </details>}
  </section>;
}
async function fetchData<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path,{credentials:"same-origin", cache:"no-store", ...options});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw Error(typeof data.detail === "string" ? data.detail : typeof data.message === "string"
    ? data.message : "작업 상태를 확인할 수 없습니다. 프로젝트를 다시 열어 확인하세요.");
  return data;
}
function body(csrf: string, data: object) {return {method:"POST",body:new URLSearchParams({csrf_token:csrf,payload:JSON.stringify(data)})};}

function CoverPicker({project,disabled,choose}:{project:Project;disabled:boolean;choose:(choice:"a"|"b"|"prepare")=>Promise<string>}) {
  const [saving,setSaving]=useState("");
  const [error,setError]=useState("");
  async function save(choice:"a"|"b"|"prepare"){
    setSaving(choice);setError("");
    try {setError(await choose(choice));}
    finally {setSaving("");}
  }
  const covers=project.cover_urls;
  return <section className="cw-covers" aria-label="대표 썸네일">
    <div><strong>대표 썸네일</strong><small>{saving==="prepare"?"장면 분석 중…":saving?"저장 중…":covers?"선택 즉시 저장":"추가 비용 없음"}</small></div>
    {covers?<div className="cw-cover-grid">{(["a","b"] as const).map(slot=>{
      const src=media(covers[slot]),active=slot===project.cover_selected;
      const name="썸네일 "+slot.toUpperCase();
      return src&&<div key={slot}>
        <button type="button" aria-label={name+" 선택"} aria-pressed={active} disabled={disabled||!!saving}
          onClick={()=>{if(!active)void save(slot);}}>
          <img src={src} alt={name}/><span>{active&&<CircleCheck size={14}/>}{active?"대표":slot.toUpperCase()+" 선택"}</span>
        </button>
        <a href={src} download={(project.title||"쇼츠").replace(/[\\/:*?"<>|]/g," ").slice(0,55)+"-"+slot.toUpperCase()+".jpg"} aria-label={name+" 저장"}><Download size={14}/>저장</a>
      </div>;
    })}</div>:project.cover_pending?<small role="status">완성 영상에서 썸네일 두 장을 준비하고 있습니다.</small>:<>
      {project.cover_failed&&<small role="status">영상은 저장됐습니다. 파일과 저장 공간을 확인한 뒤 썸네일만 다시 만들 수 있습니다.</small>}
      <button type="button" disabled={disabled||!!saving} onClick={()=>void save("prepare")}>
        {saving?<LoaderCircle size={15}/>:<Film size={15}/>}{project.cover_failed?"썸네일만 다시 만들기":"썸네일 2개 만들기"}</button></>}
    {error&&<small role="alert">{error}</small>}
  </section>
}

function CastPicker({library, selected, onSelect, onDeleted, csrf, refresh, reuse, setReuse}: {
  library: Member[]; selected: Record<string,string>; onSelect: (v: Record<string,string>)=>void;
  onDeleted:(id:string)=>void; csrf:string; refresh:()=>Promise<void>; reuse:boolean; setReuse:(value:boolean)=>void;
}) {
  const [upload,setUpload] = useState<File|null>(null), [name,setName] = useState(""), [description,setDescription] = useState("");
  const [busy,setBusy] = useState(false), [message,setMessage] = useState("");
  const fileInput = useRef<HTMLInputElement>(null), lock = useRef(false);
  const picker = useRef<HTMLDialogElement>(null), trigger = useRef<HTMLButtonElement>(null);
  const [remove,setRemove]=useState<Member|null>(null), [removeError,setRemoveError]=useState(""), [notice,setNotice]=useState("");
  const cancelButton=useRef<HTMLButtonElement>(null), deleteTrigger=useRef<HTMLButtonElement|null>(null);
  const doneButton=useRef<HTMLButtonElement>(null);
  const selectedCount=Object.keys(selected).length;
  useEffect(()=>{if(remove) cancelButton.current?.focus();},[remove]);
  function cancelRemove() {
    setRemove(null);setRemoveError("");
    requestAnimationFrame(()=>deleteTrigger.current?.isConnected?deleteTrigger.current.focus():doneButton.current?.focus());
  }
  async function deleteMember(member:Member) {
    if(lock.current || !member.revision || !csrf)return;
    lock.current=true;setBusy(true);setRemoveError("");
    try {
      const result=await fetchData<{deleted:boolean}>(`/api/studio/characters/profiles/${encodeURIComponent(member.id)}/delete`,
        {method:"POST",body:new URLSearchParams({csrf_token:csrf,revision:String(member.revision),consent:"true"})});
      if(result.deleted!==true)throw Error("캐릭터 등록 삭제 결과를 확인하세요.");
      onDeleted(member.id);setRemove(null);setNotice(member.name+" 캐릭터 등록을 삭제했습니다.");
      requestAnimationFrame(()=>doneButton.current?.focus());
    } catch {
      setRemoveError("삭제 결과를 확인할 수 없습니다. 취소한 뒤 보관함에서 캐릭터를 다시 확인하세요.");
      try {await refresh();} catch { /* Keep the confirmation and its error visible. */ }
    } finally {lock.current=false;setBusy(false);}
  }
  async function register() {
    if (!upload || !name.trim() || !csrf || lock.current) return;
    lock.current = true; setBusy(true); setMessage("");
    try {
      if (upload.size > 10*1024*1024 || !["image/png","image/jpeg"].includes(upload.type)) throw Error("10MB 이하의 PNG 또는 JPG 이미지를 선택하세요.");
      const appearance = description.trim();
      if (appearance && (!/[a-z]/i.test(appearance) || /[가-힣]/.test(appearance)))
        throw Error("외형 특징은 영어로 입력하거나 비워 두세요. 비워 두면 원본 이미지의 외형을 사용합니다.");
      const form = new FormData();
      form.set("csrf_token",csrf);form.set("save_to_library","true");form.set("name",name.trim());form.set("reference",upload);
      const asset = await fetchData<{id:string}>("/api/studio/characters/library",{method:"POST",body:form});
      const profile = {name_ko:name.trim(),appearance:appearance||"Match the character's appearance in the original reference image.",personality:"이야기에 따라 설정",
        comedy_formula:{world:"",setup:"줄거리에 맞춰 설정",reaction:"장면에 맞춰 설정"}};
      const member = await fetchData<Member>("/api/studio/characters/profiles/save",{method:"POST",body:new URLSearchParams({
        csrf_token:csrf,asset:asset.id,profile:JSON.stringify(profile),revision:"0"})});
      onSelect({...selected,[member.id]:""});setUpload(null);setName("");setDescription("");
      if(fileInput.current)fileInput.current.value="";
      setMessage("보관함에 저장하고 배역에 추가했습니다.");await refresh();
    } catch (error) {setMessage(error instanceof Error ? error.message : "캐릭터 저장 상태를 확인하세요.");}
    finally {lock.current=false;setBusy(false);}
  }
  return <div className="cw-cast">
    <button type="button" ref={trigger} className="cw-open-cast" aria-haspopup="dialog" aria-label="출연 캐릭터 자동 캐스팅"
      disabled={busy} onClick={()=>{setNotice("");picker.current?.showModal();}}>
      <Users size={21}/><strong>출연 캐릭터 자동 캐스팅</strong><span>{selectedCount?selectedCount+"명 선택":"보관함에서 선택"}</span>
    </button>
    <details className="cw-upload"><summary>내 이미지로 캐릭터 등록</summary><div>
      <label>원본 이미지<input ref={fileInput} type="file" accept="image/png,image/jpeg" onChange={e=>setUpload(e.target.files?.[0]??null)}/></label>
      <div className="cw-fields"><label>이름<input value={name} maxLength={60} onChange={e=>setName(e.target.value)}/></label>
        <label>외형 특징 (영어, 선택)<input value={description} maxLength={400} placeholder="비워 두면 원본 이미지 사용" onChange={e=>setDescription(e.target.value)}/></label></div>
      <button type="button" disabled={busy||!upload||!name.trim()} onClick={()=>void register()}>캐릭터 등록</button>
      {message && <p role="status">{message}</p>}
    </div></details>
    <dialog ref={picker} className="cw-cast-dialog" aria-labelledby="cw-cast-title"
      onKeyDown={e=>{if(e.key==="Enter"&&e.target instanceof HTMLInputElement&&e.target.type==="text")e.preventDefault();}}
      onCancel={e=>{if(busy||remove)e.preventDefault();if(remove&&!busy)cancelRemove();}}
      onClose={()=>{setRemove(null);setRemoveError("");trigger.current?.focus();}}>
      <div className="cw-cast-header"><div><h2 id="cw-cast-title">출연 캐릭터 자동 캐스팅</h2>
        <p>함께 출연할 캐릭터를 선택하고 배역을 지정하세요. 비워 둔 배역은 AI가 정합니다.</p></div>
        <button type="button" className="cw-icon" aria-label="캐스팅 창 닫기" disabled={busy} onClick={()=>picker.current?.close()}><X size={20}/></button>
      </div>
      {remove ? <div className="cw-cast-confirm" role="group" aria-label="캐릭터 등록 삭제 확인">
        <h3>‘{remove.name}’ 캐릭터 등록을 삭제할까요?</h3>
        <p>보관함과 이번 출연 목록에서 제외됩니다. 원본 이미지와 이전 작품은 계속 열 수 있습니다.</p>
        {removeError&&<p role="alert">{removeError}</p>}
        <div><button ref={cancelButton} type="button" disabled={busy} onClick={cancelRemove}>취소</button>
          <button className="cw-remove-confirm" type="button" disabled={busy||!!removeError} onClick={()=>void deleteMember(remove)}>등록 삭제 확인</button></div>
      </div> : <><div className="cw-cast-body">
      <label className="cw-check"><input type="checkbox" checked={reuse} onChange={e=>setReuse(e.target.checked)}/>빈 배역에 보관함 캐릭터 활용</label>
      {library.length > 0 ? <div className="cw-library">{library.map(member=>{
      const checked = Object.hasOwn(selected,member.id), preview = media(member.preview_url);
      return <div key={member.id} className="cw-member" data-picked={checked}>
        <label><span className="cw-portrait">{preview ? <img src={preview} loading="lazy" alt=""/> : <Users size={32}/>}</span>
          <span className="cw-member-name"><input type="checkbox" checked={checked} onChange={e=>{const next={...selected};
          if(e.target.checked)next[member.id]="";else delete next[member.id];onSelect(next);}}/>
          {member.name}</span></label>
        {checked && <input aria-label={member.name+"의 배역"} maxLength={80} placeholder="배역 자동 배정" value={selected[member.id]}
          onChange={e=>onSelect({...selected,[member.id]:e.target.value})}/>}
        {member.revision && <button type="button" className="cw-member-remove" aria-label={member.name+" 삭제"} onClick={e=>{
          deleteTrigger.current=e.currentTarget;setNotice("");setRemoveError("");setRemove(member);}}><Trash2 size={14}/>삭제</button>}
      </div>;
    })}</div> : <small>보관함에 등록된 캐릭터가 없습니다.</small>}
      {notice&&<p role="status">{notice}</p>}
      </div><div className="cw-cast-footer"><span>{selectedCount?selectedCount+"명 선택":"자동 캐스팅"}</span>
        <button ref={doneButton} type="button" className="cw-primary" onClick={()=>picker.current?.close()}>선택 완료</button></div></>}
    </dialog>
  </div>;
}

function Archive() {
  const [open,setOpen]=useState(false),[rows,setRows]=useState<OldWork[]|null>(null),[error,setError]=useState(""),[active,setActive]=useState("");
  useEffect(()=>{if (!open || rows) return;const ctrl=new AbortController();setError("");
    fetchData<{collections:{jobs:OldWork[]}}>("/api/studio/modules/characters",{signal:ctrl.signal})
      .then(data=>setRows(data.collections.jobs.filter(job=>!job.trashed)))
      .catch(e=>{if(!ctrl.signal.aborted)setError(e.message);});return ()=>ctrl.abort();
  },[open,rows]);
  const work=rows?.find(row=>row.id===active), movie=media(work?.mediaUrl);
  return <details onToggle={e=>setOpen(e.currentTarget.open)} className="cw-archive"><summary>이전 제작물 열기</summary>
    {open && <>{error ? <p role="alert">{error}</p> : !rows ? <p>불러오는 중…</p> : !rows.length ? <p>이전 제작물이 없습니다.</p> :
      <label>이전 프로젝트<select value={active} onChange={e=>setActive(e.target.value)}><option value="">작품 선택</option>
        {rows.map(row=><option key={row.id} value={row.id}>{row.story?.title || row.topic || row.id}</option>)}
      </select></label>}
      {work && <div><h3>{work.story?.title || work.topic}</h3>{movie && <><video controls preload="metadata" src={movie}/>
        <a href={movie+"?download=true"} download>완성 MP4 저장</a></>}
        {work.scenes?.map(scene=><p key={scene.position}>{scene.position}. {scene.caption} {media(scene.mediaUrl) &&
          <a href={media(scene.mediaUrl)} download>장면 저장</a>}</p>)}
        <a download={"캐릭터-프로젝트-"+work.id+".json"} href={"data:application/json;charset=utf-8,"+encodeURIComponent(JSON.stringify({title:work.topic,story:work.story,scenes:work.scenes?.map(s=>({position:s.position,caption:s.caption}))},null,2))}>대본·장면 정보 저장</a>
      </div>}
    </>}
  </details>;
}

export default function CharacterShortsWorkspace() {
  const [catalog,setCatalog]=useState<Summary|null>(null),[selected,setSelected]=useState<Project|null>(null);
  const [topic,setTopic]=useState("");
  const [synopsis,setSynopsis]=useState(""),[duration,setDuration]=useState(""),[style,setStyle]=useState("자동"),[model,setModel]=useState("");
  const [klingMode,setKlingMode]=useState<KlingMode>("draft");
  const [cast,setCast]=useState<Record<string,string>>({}),[reuse,setReuse]=useState(false),[save,setSave]=useState(true);
  const [castingMode,setCastingMode]=useState<CastingMode>("auto");
  const [characterDescription,setCharacterDescription]=useState("");
  const [expression,setExpression]=useState<ExpressionTone>("auto");
  const [directing,setDirecting]=useState<DirectingStyle>("auto");
  const [production,setProduction]=useState<ProductionMode>("auto");
  const [mainChoice,setMainChoice]=useState<Genre>("auto"),[subChoice,setSubChoice]=useState<Genre|"">("auto");
  const [speechChoice,setSpeechChoice]=useState<"auto"|"on"|"off">("auto");
  const [suggestion,setSuggestion]=useState<Suggestion>();
  const fromClaude=suggestion && suggestion.synopsis===synopsis.trim();
  const autoChoice=fromClaude?suggestion:manualSuggestion(synopsis);
  const {genre,secondary_genre:secondaryGenre,dialogue}=resolveStory(autoChoice,mainChoice,subChoice,speechChoice);
  const MainIcon=genreIcons[genre]||Clapperboard;
  const SubIcon=secondaryGenre?genreIcons[secondaryGenre]:Layers;
  const [reactionDesign,setReactionDesign]=useState<ReactionDesign>("auto");
  const [previewVersion,setPreviewVersion]=useState(0);
  const [reactionStyle,setReactionStyle]=useState<ReactionStyle>("auto");
  const [reviewMode,setReviewMode]=useState<ReviewMode>("image");
  const [series,setSeries]=useState(""), [reference,setReference]=useState("");
  const userPickedStyle=useRef(false);
  const [withStats,setWithStats]=useState(false);
  const [stats,setStats]=useState<Record<string,string>>({});
  const [seenStep,setSeenStep]=useState("");
  function useEpisode(key:string){
    const work=catalog?.projects.find(p=>p.id===key);
    setReference(key);setStats({});setWithStats(false);
    if(!work||!catalog)return;
    setSeries(work.series_name||work.title.slice(0,60));
    const originals={...work.series_cast};
    for(const group of catalog.cast_groups??[]){
      if(group.series===work.series_name && catalog.series_styles?.[group.series]==="실사풍"){
        for(const [id,role] of Object.entries(group.cast))if(Object.hasOwn(originals,id))originals[id]=role;
      }
    }
    const usable=Object.entries(originals).filter(([id])=>catalog.library.some(c=>c.id===id));
    setCast(Object.fromEntries(usable));
    setError(usable.length===Object.keys(originals).length?"":"보관함에 없는 이전 배역은 제외했습니다. 출연진을 확인해 주세요.");
    setMainChoice(work.applied_genre||work.genre||"auto");setSubChoice(work.applied_secondary_genre||work.secondary_genre||"");
    setDirecting(work.directing_style||"auto");
    if(!userPickedStyle.current){
      const preset=catalog.series_styles?.[work.series_name||""];
      setStyle(!preset&&work.visual_style&&work.visual_style!=="auto"?work.visual_style:"자동");
    }
    setProduction(work.production_mode??"precise");
    setSpeechChoice(work.dialogue_enabled===false?"off":"on");
    setReactionStyle(work.reaction_style||"auto");setReactionDesign(work.reaction_design||"auto");
    setTopTitle(work.top_title_enabled!==false);setMusic(work.music_enabled!==false);setMusicSource(work.music_source||"native");
  }
  const [topTitle,setTopTitle]=useState(true);
  const [previewScene,setPreviewScene]=useState("");
  const [seenStill,setSeenStill]=useState("");
  const [confirmedAudio,setConfirmedAudio]=useState("");
  const [acceptedStill,setAcceptedStill]=useState("");
  const synopsisInput = useRef<HTMLTextAreaElement>(null);
  const [writing,setWriting]=useState(false);
  const [audioPreference,setAudioPreference]=useState("auto"),[captions,setCaptions]=useState(true),[music,setMusic]=useState(true),[reshoot,setReshoot]=useState(false);
  const [repairImages,setRepairImages]=useState(true);
  const [musicSource,setMusicSource]=useState<MusicSource>("native");
  const chosenModel=model?catalog?.models.find(item=>item.id===model):catalog?.models[0];
  const canSelectNativeMusic=chosenModel?.native_music===true;
  const effectiveMusicSource=music && canSelectNativeMusic ? musicSource : "post";
  const [stillNote,setStillNote]=useState(""),[stillConsent,setStillConsent]=useState(false);
  const [ceiling,setCeiling]=useState(""),[consent,setConsent]=useState(false),[regen,setRegen]=useState("");
  const [retakeDirection,setRetakeDirection]=useState(""),[referencePrevious,setReferencePrevious]=useState(false);
  const retakeInput=useRef<HTMLTextAreaElement>(null);
  const [acceptedPrior,setAcceptedPrior]=useState("");
  const priorReview=selected?.prior_claude_review;
  const [edits,setEdits]=useState<Record<string,Partial<Directions>>>({});
  const [subtitleEdit,setSubtitleEdit]=useState<{version:string; values:Record<number,string>}>({version:"",values:{}});
  const [customEdit,setCustomEdit]=useState<{name:string;recipe:EditRecipe}|null>(null);
  const [useLatest,setUseLatest]=useState(false);
  const chosenEdit=customEdit?.recipe??(useLatest?selected?.latest_edit:undefined)??selected?.edit_suggestion;
  const [editFileBlocked,setEditFileBlocked]=useState(false);
  const [error,setError]=useState(""),[pollError,setPollError]=useState(""),[busy,setBusy]=useState(false);
  const [removeTarget,setRemoveTarget]=useState<Project|null>(null),[removeError,setRemoveError]=useState(""),[removedNotice,setRemovedNotice]=useState("");
  const removeDialog=useRef<HTMLDialogElement>(null);
  const lock=useRef(false), revision=useRef(0), focusId=useRef(""), alive=useRef(true);
  const [refresh,setRefresh]=useState(0);
  useEffect(()=>{
    const dialog=removeDialog.current;
    if(removeTarget && dialog && !dialog.open) dialog.showModal();
    else if(!removeTarget && dialog?.open) dialog.close();
  },[removeTarget]);
  const actions=selected?.available_actions ?? [];
  const retakeScene=selected?.scenes.find(scene=>scene.id===regen);
  const single=!!selected?.single_video;
  const canReferencePrevious=!single&&retakeScene?.can_reference_previous===true;
  useEffect(()=>{if(regen)retakeInput.current?.focus();},[regen]);
  function chooseRetake(sceneId:string) {
    const scene=selected?.scenes.find(s=>s.id===sceneId);
    setRegen(sceneId);setRetakeDirection("");setReferencePrevious(!!scene?.can_reference_previous && !!scene.reference_recommended);setConsent(false);
  }
  const subtitleValues:Record<number,string>=subtitleEdit.version===selected?.caption_version?subtitleEdit.values:{};
  const subtitleChanges=Object.entries(subtitleValues).map(([i,text])=>({index:Number(i),text:text.trim()}))
    .filter(c=>c.text!==selected?.caption_lines?.[c.index]?.[2]);
  async function loadCatalog() {
    const data=await fetchData<Summary>(root);
    if(alive.current)setCatalog(data);
    return data;
  }
  function select(project:Project|null) {
    setPreviewScene("");
    setAcceptedPrior("");
    setEdits({});
    setCustomEdit(null);
    setUseLatest(false);
    setSubtitleEdit({version:"",values:{}});
    setEditFileBlocked(false);
    ++revision.current;focusId.current=project?.id??"";setSelected(project);chooseRetake("");setError("");setPollError("");
    setCeiling(project?.approved_usd != null ? String(project.approved_usd) : "");
    const here=new URL(location.href);
    if(project)here.searchParams.set("project",project.id);else here.searchParams.delete("project");
    history.replaceState(history.state,"",here);
  }
  useEffect(()=>{
    alive.current=true;let active=true;
    loadCatalog().then(data=>{if(!active)return;
      const key=new URLSearchParams(location.search).get("project");
      if(key){const previous=data.projects.find(p=>p.id===key);if(previous)select(previous);else setError("선택한 프로젝트를 찾을 수 없습니다.");}
      else {
        const activeProject=data.projects.find(p=>["running","collecting","queued"].includes(p.status))??
          data.projects.find(p=>p.status==="awaiting_script_approval"||p.approval_step);
        if(activeProject)select(activeProject);
      }
    }).catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;alive.current=false;};
  },[refresh]);
  const id=selected?.id;
  const step=selected?.approval_step;
  useEffect(()=>{setStillNote("");setStillConsent(false);},[selected?.id,selected?.editable_start]);
  useEffect(()=>{setStillConsent(false);},[selected?.updated_at]);
  useEffect(()=>{setConsent(false);},[step?.token,selected?.status]);
  const beforeImage=selected?.status==="awaiting_script_approval"&&["image","manual"].includes(selected.review_mode||"");
  useEffect(()=>{
    if(selected?.status==="complete" && selected.output_url)setPreviewScene("");
  },[id,selected?.status,selected?.output_url]);
  useEffect(()=>{
    if(!id)return;
    let timer:ReturnType<typeof setTimeout>;const ctrl=new AbortController();
    const poll=async()=>{
      const at=revision.current;
      try {
        const project=await fetchData<Project>(root+"/projects/"+encodeURIComponent(id),{signal:ctrl.signal});
        if(ctrl.signal.aborted)return;
        if(at===revision.current && !lock.current && focusId.current===id){
          setSelected(project);setPollError("");
          setCatalog(old=>old?{...old,projects:old.projects.map(p=>p.id===id?project:p)}:old);
        }
        if(["running","queued","collecting"].includes(project.status) || project.cover_pending || lock.current)
          timer=setTimeout(poll,2000);
      } catch(e){if(!ctrl.signal.aborted){setPollError("진행 상태를 다시 확인 중입니다.");timer=setTimeout(poll,5000);}}
    };void poll();return ()=>{ctrl.abort();clearTimeout(timer);};
  },[id,selected?.status,refresh]);
  function syncProject(project:Project) {
    setCatalog(old=>old?{...old, projects:[project,...old.projects.filter(p=>p.id!==project.id)]}:old);
    select(project);
  }
  async function chooseCover(choice:"a"|"b"|"prepare"){
    if(lock.current||!catalog?.csrfToken||!selected?.cover_version)return "작품을 다시 열어 주세요.";
    const current=selected.id, at=++revision.current;
    lock.current=true;setBusy(true);
    try{
      const result=await fetchData<Project>(root+"/projects/"+encodeURIComponent(current)+"/set-cover",
        body(catalog.csrfToken,{version:selected.cover_version,choice}));
      if(alive.current && at===revision.current && focusId.current===current){
        setSelected(result);
        setCatalog(old=>old?{...old,projects:old.projects.map(p=>p.id===current?result:p)}:old);
      }
      return "";
    }catch(e){return e instanceof Error?e.message:"썸네일을 저장하지 못했습니다.";}
    finally {lock.current=false;if(alive.current)setBusy(false);}
  }
  function newProject() {
    setDirecting("auto");
    setProduction("auto");
    userPickedStyle.current=false;
    setTopic("");setSynopsis("");setDuration("");setStyle("자동");setModel("");setKlingMode("draft");setCast({});setCastingMode("auto");setCharacterDescription("");
    setMainChoice("auto");setSubChoice("auto");setSuggestion(undefined);setExpression("auto");setSpeechChoice("auto");setCaptions(true);setMusic(true);
    setTopTitle(true);setMusicSource("native");setReviewMode("image");setReactionStyle("auto");setReactionDesign("auto");setSeries("");setReference("");setWithStats(false);setStats({});
    setAudioPreference("auto");setReshoot(false);setRepairImages(true);setReuse(false);setSave(true);select(null);
    // Production can add cast members while this tab still holds the initial catalog.
    const at=revision.current;
    void fetchData<Summary>(root).then(({library,cast_groups})=>{
      if(alive.current && revision.current===at)
        setCatalog(old=>old?{...old,library,cast_groups}:old);
    }).catch(()=>{if(alive.current && revision.current===at)setError("보관함을 갱신하지 못했습니다. 제작실을 새로고침해 주세요.");});
    requestAnimationFrame(()=>synopsisInput.current?.focus());
  }
  async function deleteProject() {
    if(!removeTarget?.can_delete || !removeTarget.updated_at || !catalog?.csrfToken || lock.current || removeError) return;
    const target=removeTarget;
    lock.current=true;setBusy(true);
    try {
      const result=await fetchData<{deleted:string}>(root+"/projects/"+encodeURIComponent(target.id)+"/delete",
        body(catalog.csrfToken,{confirm:true,expected_updated_at:target.updated_at}));
      if(result.deleted!==target.id) throw Error("삭제 결과를 확인할 수 없습니다. 목록을 다시 확인해 주세요.");
      if(!alive.current)return;
      setCatalog(previous=>previous?{...previous,projects:previous.projects.filter(row=>row.id!==target.id)}:null);
      if(focusId.current===target.id)newProject();
      setRemoveTarget(null);setRemovedNotice("〈"+target.title+"〉 작품을 삭제했습니다.");
      if(typeof BroadcastChannel!=="undefined"){
        const channel=new BroadcastChannel("newsflow-library");
        channel.postMessage({type:"character-project-deleted",id:target.id});channel.close();
      }
    } catch(err) {
      if(alive.current){
        setRemoveError(err instanceof Error?err.message:"삭제 결과를 확인할 수 없습니다.");
        try {
          const current=await loadCatalog();
          if(alive.current && focusId.current===target.id && !current.projects.some(row=>row.id===target.id))newProject();
        } catch { /* The displayed error remains available for a manual refresh. */ }
      }
    } finally {lock.current=false;if(alive.current)setBusy(false);}
  }
  const revisable = selected?.revision_scenes ?? [];
  const changedDirections = revisable.flatMap(scene=>{
    const changes = Object.fromEntries(directionKeys.flatMap(field=>{
      const value=edits[scene.id]?.[field]?.trim();
      return value!==undefined && value!==scene[field].trim() ? [[field,value]] : [];
    }));
    return Object.keys(changes).length ? [{id:scene.id,...changes}] : [];
  });
  const canRevise = !revisable.length || (Boolean(selected?.rejected_draft_id) && changedDirections.some(item=>item.id===revisable[0].id
    && (selected?.rejected_frame ? selected.rejected_frame in item : "start" in item || "end" in item))
    && changedDirections.every(item=>Object.values(item).every(Boolean)));
  async function changeTitle(enabled:boolean) {
    if(!selected){setTopTitle(enabled);return;}
    if(lock.current||!catalog?.csrfToken)return;
    lock.current=true;setBusy(true);++revision.current;setError("");
    try {
      const project=await fetchData<Project>(root+"/projects/"+encodeURIComponent(selected.id)+"/set-title",
        body(catalog.csrfToken,{top_title_enabled:enabled,expected_revision:selected.title_preference_revision??0}));
      if(alive.current && focusId.current===project.id){
        setSelected(project);setPollError("");
        setCatalog(old=>old?{...old,projects:old.projects.map(p=>p.id===project.id?project:p)}:old);
      }
    } catch(e){if(alive.current)setError(e instanceof Error?e.message:"제목 설정을 저장하지 못했습니다.");}
    finally {lock.current=false;if(alive.current)setBusy(false);}
  }
  async function run(request:"create"|"save-title-edit"|"save-music-edit"|Action) {
    const titleOnly=request==="save-title-edit";
    const musicOnly=request==="save-music-edit";
    const action=titleOnly||musicOnly?"save-edit":request;
    const recipe=titleOnly?selected?.edit_suggestion:chosenEdit;
    if(lock.current||!catalog?.csrfToken)return;
    if(action==="create" && !chosenModel)return;
    if(action!=="create" && (!selected||!actions.includes(action)))return;
    if(["start","resume","regenerate","approve-script"].includes(action) && (!consent||!Number.isFinite(Number(ceiling))||Number(ceiling)<=0))return;
    if((action==="start" || action==="resume" || action==="approve-script") && priorReview?.token && acceptedPrior!==priorReview.token)return;
    if(action==="save-edit"&&(!selected?.updated_at || (musicOnly?!selected.music_remix_available:
      ((!titleOnly && editFileBlocked) || !recipe))))return;
    if(action==="confirm-start" && (!board||!stillReady))return;
    if(action==="resume"&&(!canRevise||!stillReady))return;
    if(action==="edit-start" && (!selected?.editable_start || !stillConsent || !stillNote.trim()
       || !(Number(selected.approved_usd)>0) || (priorReview?.token && acceptedPrior!==priorReview.token)))return;
    lock.current=true;setBusy(true);++revision.current;setError("");
    try {
      const data = action==="create" ? {script_review_required:reviewMode!=="auto",review_mode:reviewMode,reaction_style:reactionStyle,reaction_design:reactionDesign,series_name:series.trim(),reference_project:reference,
        ...(reference&&withStats?{use_performance:true,...Object.fromEntries(Object.entries(stats).filter(([,value])=>value!=="").map(([k,v])=>[k,Number(v)]))}:{}),...(topic.trim()?{topic:topic.trim()}:{}),synopsis:synopsis.trim(),duration_seconds:duration?Number(duration):null,
        style:style==="자동"?"auto":style,model:chosenModel?.id,...(chosenModel?.id===kling45?{kling_mode:klingMode}:{}),
        cast:Object.entries(cast).map(([character_id,role])=>({character_id,role:role.trim()})),
        casting_mode:castingMode,...(characterDescription.trim()?{new_character_description:characterDescription.trim()}:{}),
        expression_tone:expression,production_mode:production,directing_style:directing,reuse_library:reuse,save_characters:save,audio_preference:dialogue?audioPreference:"auto",
        genre,secondary_genre:secondaryGenre||null,dialogue_enabled:dialogue,top_title_enabled:topTitle,
        subtitles_enabled:dialogue&&captions,music_enabled:music,music_source:effectiveMusicSource,auto_image_repair:repairImages,auto_reshoots:reshoot?1:0} : action==="pause"||action==="collect" ? {} : action==="save-captions" ?
        {expected_updated_at:selected!.updated_at,expected_sha256:selected!.caption_version,changes:subtitleChanges} : action==="save-edit" ?
        (musicOnly?{music_only:true,reviewed:true,expected_updated_at:selected!.updated_at}:
        {reviewed:true,expected_updated_at:selected!.updated_at,recipe,top_title_enabled:titleChoice}) :
        action==="confirm-start" ? {reviewed_board:board,expected_updated_at:selected!.updated_at} :
        action==="edit-start" ? {consent:true,external_references:true,max_cost_usd:Number(selected!.approved_usd),
          expected_updated_at:selected!.updated_at,source_asset:selected!.editable_start,still_note:stillNote.trim(),
          ...(priorReview?.token?{prior_claude_review_token:acceptedPrior}:{})} :
        {consent:true,external_references:true,max_cost_usd:Number(ceiling),...(action==="regenerate"?{scene_id:regen,
          retake_direction:retakeDirection.trim(),reference_previous:canReferencePrevious&&referencePrevious,
          top_title_enabled:titleChoice}:{}),
          ...((action==="start" || action==="resume" || action==="approve-script") && priorReview?.token && acceptedPrior===priorReview.token ? {prior_claude_review_token:acceptedPrior} : {}),
          ...(action==="resume" && step ? {step_token:step.token,expected_updated_at:selected!.updated_at} : {}),
          ...(action==="resume" && board ? {reviewed_board:board,expected_updated_at:selected!.updated_at} : {}),
          ...(listen ? {listened_clip:listen,expected_updated_at:selected!.updated_at} : {}),
          ...(action==="resume" && revisable.length ? {rejected_draft_id:selected!.rejected_draft_id,scene_revisions:changedDirections} : {})};
      const path=action==="create"?root+"/projects":root+"/projects/"+encodeURIComponent(selected!.id)+"/"+action;
      const project=await fetchData<Project>(path,body(catalog.csrfToken,data));
      if(alive.current){
        syncProject(project);
        if(action==="create")requestAnimationFrame(()=>document.getElementById("cw-production")?.scrollIntoView({block:"nearest"}));
      }
    } catch(e){if(alive.current)setError(e instanceof Error?e.message:"요청 결과를 확인하세요.");}
    finally {lock.current=false;if(alive.current)setBusy(false);}
  }
  const groups=(catalog?.cast_groups??[]).filter(group=>Object.keys(group.cast).every(key=>
    catalog?.library.some(member=>member.id===key)));
  const projectTeams=groups.filter(g=>g.series===selected?.series_name &&
    Object.keys(g.cast).every(key=>Object.hasOwn(selected?.series_cast??{},key)));
  const seriesOptions=Array.from(new Set([...groups.map(group=>group.series),...Object.keys(catalog?.series_styles??{})]));
  const seriesDefault=catalog?.series_styles?.[series.trim().replace(/\s+/g," ")]==="실사풍"?"실사풍":"";
  const effectiveStyle=style==="자동"&&seriesDefault?seriesDefault:style;
  const seriesGroups=groups.filter(group=>group.series===series.trim());
  function changeSeries(value:string){
    if(value.trim()!==series.trim()){
      if(!userPickedStyle.current)setStyle("자동");
      setReference("");setStats({});setWithStats(false);
      const next={...cast};
      for(const group of seriesGroups){
        for(const [key,role] of Object.entries(group.cast)){
          if(next[key]===role)delete next[key];
        }
      }
      setCast(next);
    }
    setSeries(value);
  }
  function toggleGroup(group:CastGroup, active:boolean){
    const next={...cast};
    if(active){
      for(const key of Object.keys(group.cast)) delete next[key];
    }else{
      if(Object.keys({...next,...group.cast}).length>24){setError("출연진은 24명까지 선택할 수 있습니다.");return;}
      if(series && series!==group.series){setReference("");setStats({});setWithStats(false);}
      if(group.series!==series&&!userPickedStyle.current)setStyle("자동");
      setSeries(group.series);
      Object.assign(next,group.cast);
    }
    setCast(next);
  }
  const movie=media(selected?.output_url);
  const scenes=productionClips(selected);
  // A saved final cut includes every scene, even when its source clip retains a review status.
  const savedFinal=selected?.status==="complete" && Boolean(movie);
  const availablePreviews=scenes.filter(scene=>media(scene.video_url)||media(scene.preview_url));
  const showFinal=!!movie && (previewScene==="final" || (savedFinal&&!previewScene));
  const previewed=showFinal?undefined:availablePreviews.find(scene=>scene.id===previewScene)
    ??availablePreviews.find(scene=>scene.id===selected?.current_scene_id)??availablePreviews.at(-1);
  const previewVideo=showFinal?movie:media(previewed?.video_url), previewImage=media(previewed?.preview_url);
  const finalLabel=savedFinal?"완성 영상":"이전 완성 영상";
  const previewLabel=previewed?clipName(single,scenes.indexOf(previewed))+(previewVideo?phaseLabel(previewed):" 스토리보드"):finalLabel;
  const titleChoice=selected?(selected.top_title_enabled??false):topTitle;
  const chargeAction:Action|null=regen&&actions.includes("regenerate")?"regenerate":actions.includes("start")?"start":actions.includes("approve-script")?"approve-script":actions.includes("resume")?"resume":null;
  const auditOnly=selected?.script_review_required===true && chargeAction==="resume" && selected.stage==="plan" && !!selected.script_scenes?.length;
  const scriptOnly=auditOnly || (selected?.script_review_required===true && (chargeAction==="start" || (chargeAction==="resume" && selected.script_scenes?.length===0)));
  const board=chargeAction==="resume"?selected?.held_board:null;
  const boardKey=board?selected?.id+":"+board.source+":"+board.signature:"";
  const draftClip=!!selected?.listen_clip && scenes.some(s=>s.id===selected.listen_clip?.scene_id && s.video_phase==="draft");
  const listen=chargeAction==="resume"&&!draftClip?selected?.listen_clip:null;
  const listenKey=listen?selected?.id+":"+listen.sha256+":"+selected?.updated_at:"";
  const stillReady=(!step?.preview_url||seenStep===step.token)&&!(chargeAction==="resume"&&draftClip)&&(!board||(seenStill===boardKey&&acceptedStill===boardKey))&&(!listen||confirmedAudio===listenKey);
  const storyBrief:StoryBrief={studio:"character",idea:synopsis.trim(),topic:topic.trim()||undefined,seconds:duration?Number(duration):null,
    genre:mainChoice,secondary_genre:subChoice||null,style:effectiveStyle,dialogue:speechChoice==="auto"?undefined:speechChoice==="on",
    new_character:[castingModes[castingMode],expressionTones[expression],characterDescription.trim()].filter(Boolean).join(" · "),
    cast:catalog?.library.filter(m=>Object.hasOwn(cast,m.id)).map(m=>[m.name,cast[m.id].trim()].filter(Boolean).join(" · "))};
  return <main className="cw-studio">
    <header className="cw-heading"><Clapperboard size={25}/><h1>캐릭터 쇼츠 제작실</h1>
      <button type="button" onClick={()=>{setError("");setRefresh(v=>v+1);}} disabled={busy} aria-label="제작실 새로고침"><RefreshCw size={16}/></button></header>
    {error && <p role="alert" className="cw-error">{error}</p>}
    {removedNotice && <p className="cw-notice" role="status">{removedNotice}</p>}
    {!catalog ? !error && <p role="status">작품을 불러오는 중…</p> : <div className="cw-layout" data-project={!!selected}>
      <section className="cw-panel cw-main">
        {!selected ? <><h2>새 이야기</h2><form id="cw-new-story" onSubmit={e=>{e.preventDefault();if(!writing)void run("create");}}>
          <div className="cw-genres" role="group" aria-label="이야기 장르">
            <label className="cw-genre cw-genre-main">
              <MainIcon aria-hidden="true" size={22}/><span>주 장르</span>
              <select value={mainChoice} disabled={writing} onChange={e=>{
                const value=e.target.value as Genre;setMainChoice(value);if(value===subChoice)setSubChoice("auto");
              }}><option value="auto">자동{mainChoice==="auto"&&genre!=="auto"?" · "+genres[genre]:""}</option>
                {Object.entries(genres).filter(([value])=>value!=="auto").map(([value,name])=><option key={value} value={value}>{name}</option>)}</select>
              <ChevronDown size={17} aria-hidden="true"/>
            </label>
            <label className="cw-genre cw-genre-sub">
              <SubIcon aria-hidden="true" size={21}/><span>보조 장르</span>
              <select value={subChoice} disabled={writing} onChange={e=>setSubChoice(e.target.value as Genre|"")}>
                <option value="auto">자동{subChoice==="auto"&&synopsis.trim()?" · "+(secondaryGenre?genres[secondaryGenre]:"없음"):""}</option>
                <option value="">없음</option>{Object.entries(genres).filter(([value])=>value!=="auto"&&value!==mainChoice).map(([value,name])=><option key={value} value={value}>{name}</option>)}
              </select>
              <ChevronDown size={17} aria-hidden="true"/>
            </label>
          </div>
          <details className="cw-options"><summary>시리즈 · 이전 작품 설정 불러오기{series?" · "+series:""}</summary>
            {seriesOptions.length>0&&<label>시리즈 선택<select disabled={writing||busy} value={seriesOptions.includes(series.trim())?series.trim():""} onChange={e=>changeSeries(e.target.value)}>
              <option value="">단독 작품 또는 새 시리즈</option>
              {seriesOptions.map(name=><option key={name} value={name}>{name}</option>)}
            </select></label>}
            <label>시리즈 이름<input disabled={writing||busy} value={series} maxLength={60} placeholder="같은 이름으로 에피소드 연결" onChange={e=>changeSeries(e.target.value)}/></label>
          {seriesGroups.length>0&&<section className="cw-teams" aria-label="시리즈 출연 배역">
            <h3><Users size={16}/>{series.trim()} · 출연 배역 <small>필요한 부서만 선택</small></h3>
            <div>{seriesGroups.map(group=>{
              const active=Object.entries(group.cast).every(([key,role])=>cast[key]===role);
              return <button key={JSON.stringify([group.series,group.name])} type="button" disabled={writing||busy}
                aria-pressed={active} onClick={()=>toggleGroup(group,active)}>
                <strong>{active&&<CircleCheck size={14}/>}{group.name}</strong>
                <small>{Object.values(group.cast).map(role=>role.startsWith(group.name+" ")?role.slice(group.name.length+1):role).join(" · ")}</small>
              </button>;
            })}</div>
          </section>}
            <label>이전 작품<select disabled={writing} value={reference} onChange={e=>useEpisode(e.target.value)}>
              <option value="">선택 안 함</option>{catalog.projects.filter(p=>p.status==="complete").map(p=>
              <option key={p.id} value={p.id}>{p.series_name? p.series_name+" · ":""}{p.title}</option>)}</select></label>
            <small>출연진·배역·장르·제작 모드·연출 스타일을 불러옵니다. 대본 작성 시 이전 배경과 성격을 참고하고 사건과 결말은 다르게 구성합니다.</small>
            {reference&&<label className="cw-check"><input type="checkbox" checked={withStats} onChange={e=>setWithStats(e.target.checked)}/>이전 작품의 게시 성과를 대본에 참고</label>}
            {reference&&withStats&&<><small>저장된 실측 게시 기록이 하나일 때 사용합니다. 직접 입력한 값을 우선하며 Claude에는 연출 조언만 보냅니다.</small>
              {Object.entries({watch_seconds:"평균 시청 시간(초)",retention:"평균 시청률(%)",dropoff_seconds:"이탈 시점(초)"}).map(([key,name])=>
              <label key={key}>{name}<input type="number" min="0" step="any" max={key==="retention"?1000:key==="watch_seconds"?360:180} value={stats[key]||""}
                onChange={e=>setStats({...stats,[key]:e.target.value})} placeholder="선택 입력"/></label>)}</>}
          </details>
          <fieldset className="cw-directing cw-modes" disabled={busy}>
            <legend>제작 모드</legend>
            <div>{(Object.keys(productionModes) as ProductionMode[]).map(value=>{
              const {label,icon:Icon,hint}=productionModes[value];
              return <label key={value}>
                <input type="radio" name="production-mode" value={value} aria-label={label} aria-describedby={"cw-mode-"+value}
                  checked={production===value} onChange={()=>setProduction(value)}/>
                <span><Icon size={16} aria-hidden="true"/>{label}{value==="auto"&&<em>추천</em>}</span>
                <small id={"cw-mode-"+value}>{hint}</small>
              </label>;
            })}</div>
          </fieldset>
          <fieldset className="cw-directing" disabled={busy}>
            <legend>연출 스타일</legend>
            <div>{(Object.keys(directingStyles) as DirectingStyle[]).map(value=>{
              const {label,short,icon:Icon}=directingStyles[value];
              return <label key={value} title={label}>
                <input type="radio" name="directing-style" value={value} aria-label={label}
                  checked={directing===value} onChange={()=>setDirecting(value)}/>
                <Icon size={16} aria-hidden="true"/>{short}
              </label>;
            })}</div>
            <small role="status">{directingStyles[directing].hint}</small>
          </fieldset>
          <SynopsisAssistant priceLimit={catalog.suggestion_limit_usd} fieldId="cw-topic" csrf={catalog.csrfToken} disabled={busy} pending={writing} onPending={setWriting}
            brief={{...storyBrief,task:"topic"}} onApply={(text,_choice,fresh)=>{
              setTopic(text);
              if(fresh){setSynopsis("");setSuggestion(undefined);}
              synopsisInput.current?.focus();
            }}>
            <input id="cw-topic" type="text" maxLength={160} value={topic} onChange={e=>setTopic(e.target.value)}
              placeholder="예) 매일 아침 빈 도시락을 챙기는 아빠의 비밀"/>
          </SynopsisAssistant>
          <SynopsisAssistant priceLimit={catalog.suggestion_limit_usd} fieldId="cw-synopsis" csrf={catalog.csrfToken} disabled={busy} pending={writing} onPending={setWriting}
            brief={storyBrief} onApply={(text,choice)=>{setSynopsis(text);setSuggestion(choice);synopsisInput.current?.focus();}}>
            <textarea id="cw-synopsis" ref={synopsisInput} required maxLength={3000} value={synopsis} onChange={e=>setSynopsis(e.target.value)}
              placeholder={topic.trim()?"AI 줄거리 생성으로 주제를 이야기로 풀거나 직접 작성하세요.":"누가 어떤 일을 겪는지 들려주세요."} rows={4}/>
          </SynopsisAssistant>
          <fieldset className="cw-settings"><legend>캐릭터 선택·생성</legend>
            <CastPicker selected={cast} onSelect={setCast} library={catalog.library} csrf={catalog.csrfToken} refresh={async()=>{await loadCatalog();}}
              reuse={reuse} setReuse={setReuse} onDeleted={id=>{
                setCast(prior=>{const next={...prior};delete next[id];return next;});
                setCatalog(prior=>prior?{...prior,library:prior.library.filter(member=>member.id!==id)}:prior);}}/>
            <fieldset className="cw-kind"><legend>새 캐릭터 종류</legend>
              <div>{(Object.keys(castingModes) as CastingMode[]).map(mode=><label key={mode} data-checked={castingMode===mode}>
                <input type="radio" name="casting-mode" value={mode} checked={castingMode===mode} onChange={()=>setCastingMode(mode)}/>
                {castingModes[mode]}</label>)}</div>
            </fieldset>
            <label>새 캐릭터 설명 <input maxLength={600} value={characterDescription} onChange={e=>setCharacterDescription(e.target.value)}
              placeholder="선택 사항 · 외형, 성격 또는 맡을 역할"/></label>
            <small>{castingMode==="random"&&(characterDescription.trim()?"설명에 맞춰 새 캐릭터를 무작위로 구성합니다. ":"제작 준비 시 사람·동물·식물 중 하나를 무작위로 정합니다. ")}
              자동 제작을 시작하면 AI가 새 배역의 캐릭터 이미지를 만듭니다.</small>
            <label className="cw-check"><input type="checkbox" checked={save} onChange={e=>setSave(e.target.checked)}/>새 캐릭터를 보관함에 자동 저장</label>
          </fieldset>
          <fieldset className="cw-settings"><legend>대사와 자막</legend>
            <div className="cw-fields"><label>캐릭터 대사<select value={speechChoice} onChange={e=>setSpeechChoice(e.target.value as typeof speechChoice)}>
              <option value="auto">자동{speechChoice==="auto"&&synopsis.trim()?(dialogue?" · ON":" · OFF"):""}</option>
              <option value="on">ON · 대사 사용</option><option value="off">OFF · 대사 없음</option></select></label>
              <label className="cw-check"><input type="checkbox" disabled={!dialogue} checked={dialogue&&captions} onChange={e=>setCaptions(e.target.checked)}/>발화 자막 <b>{dialogue&&captions?"ON":"OFF"}</b></label></div>
            <small role="status">{fromClaude?"Claude 추천":"줄거리 기준 자동 추천"} · 직접 고른 항목은 유지됩니다.
              {!dialogue&&" 내레이션과 발화 자막은 끄고 감탄사·반응음은 유지합니다."}</small>
          </fieldset>
          <div className="cw-fields"><label>영상 길이<select value={duration} onChange={e=>setDuration(e.target.value)}>
            <option value="">이야기에 맞게 · 최대 45초</option>{(chosenModel?.id===kling45?klingLengths:standardLengths).map(n=><option value={n} key={n}>{n}초</option>)}</select></label>
            <label>그림체<select value={style} onChange={e=>{userPickedStyle.current=e.target.value!=="자동";setStyle(e.target.value);}}>
              <option value="자동">{seriesDefault?"시리즈 기본 · "+seriesDefault:"자동"}</option>
              {["3D 애니메이션","2D 애니메이션","스톱모션","실사풍","수채화"].map(s=><option key={s}>{s}</option>)}</select></label></div>
          {seriesDefault&&<small>이번 작품은 시작 이미지부터 영상까지 {effectiveStyle} 스타일로 제작합니다. 시리즈 기본은 {seriesDefault}입니다.</small>}
          <label>촬영 시작 방식<select value={reviewMode} onChange={e=>setReviewMode(e.target.value as ReviewMode)}>
            {Object.entries(shootingModes).map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label>
          <small>{{image:"대본 확인 후 첫 화면을 만들고 촬영 전에 한 번 더 멈춥니다.",script:"대본을 확인하면 촬영부터 합성까지 진행합니다.",auto:"승인 한도 안에서 합성까지 자동으로 진행합니다.",manual:"대본, 각 촬영 시작, 시안 확정, 최종 합성 전에 확인합니다."}[reviewMode]}</small>
          <label>캐릭터 표정<select value={expression} onChange={e=>setExpression(e.target.value as ExpressionTone)}>
            {Object.entries(expressionTones).map(([value,name])=><option key={value} value={value}>{name}</option>)}</select></label>
          <label>감정·동작 효과<select value={reactionStyle} onChange={e=>setReactionStyle(e.target.value as ReactionStyle)}>
            {Object.entries(reactionStyles).map(([value,name])=><option key={value} value={value}>{name}</option>)}</select></label>
          {reactionStyle!=="off"&&<details className="cw-options">
            <summary>효과 보관함 · {reactionDesigns[reactionDesign]}</summary>
            <small>Higgsfield가 표정과 움직임에 맞춰 효과의 종류·크기·위치와 표시 시간을 정합니다. 아래 예시는 NewsFlow가 보완할 때 사용합니다.</small>
            <div className="cw-fields">
              <label>효과 디자인<select value={reactionDesign} onChange={e=>setReactionDesign(e.target.value as ReactionDesign)}>
                {Object.entries(reactionDesigns).map(([key,label])=><option value={key} key={key}>{label}</option>)}
              </select></label>
              <button type="button" onClick={()=>setPreviewVersion(n=>1-n)}>다른 모양 보기</button>
            </div>
            <div className="cw-mark-gallery">
              {Object.entries(markLabels).map(([key,label],i)=>{
                const row=reactionDesign==="auto"?(reactionStyle==="bold"||directing==="slapstick"?2:/2D|수채화|웹툰/.test(style)?1:0):["volume","ink","pop"].indexOf(reactionDesign);
                return <span key={key}><i aria-hidden="true" style={{backgroundImage:"url("+reactionArt+")",backgroundPosition:(100*i/(Object.keys(markLabels).length-1))+"% "+(100*(row*2+previewVersion)/5)+"%"}}/>{label}</span>;
              })}
            </div>
            <small>그림체와 감정에 맞춰 크기를 조절합니다. 합성 후 화면을 확인하고 가림이 있는 효과는 옮기거나 생략합니다.</small>
          </details>}
          <details className="cw-options"><summary>음성·음악·재촬영</summary>
            <label>캐릭터 음성<select disabled={!dialogue} value={dialogue?audioPreference:"auto"} onChange={e=>setAudioPreference(e.target.value)}>
              <option value="auto">장면과 함께 생성 · 자동</option><option value="external">별도 한국어 음성 사용</option></select></label>
            <label className="cw-check"><input type="checkbox" checked={music} onChange={e=>setMusic(e.target.checked)}/>배경음악</label>
            {music && <><label>배경음악 제작 방식<select value={effectiveMusicSource} onChange={e=>setMusicSource(e.target.value as MusicSource)}>
              <option value="post">{musicSources.post}</option><option value="native" disabled={!canSelectNativeMusic}>{musicSources.native}</option>
            </select></label>
              {!canSelectNativeMusic && <small>선택한 영상 모델에서는 편집할 때 배경음악을 추가합니다.</small>}
            </>}
            <label className="cw-check"><input type="checkbox" checked={repairImages} onChange={e=>setRepairImages(e.target.checked)}/>이미지 오류 자동 수정·재검수 (최대 2회)</label>
            <label className="cw-check"><input type="checkbox" checked={reshoot} onChange={e=>setReshoot(e.target.checked)}/>오류가 확인된 영상 한 번 자동 재촬영</label>
          </details>
        </form></> : <>
          <div className="cw-title"><h2>{selected.title}</h2><span>{label(selected.status)}</span></div>
          <StoryScript project={selected}/>
          <section className="cw-settings cw-saved-settings" aria-label="저장된 제작 설정">
            <div className="cw-title"><h3>장르와 대사</h3><button type="button" disabled={busy} onClick={newProject}><Plus size={15}/>새 작품</button></div>
            {selected.genre ? <><dl><div><dt>주 장르</dt><dd>{genres[selected.applied_genre||selected.genre]}</dd></div>
              <div><dt>보조 장르</dt><dd>{genres[(selected.applied_secondary_genre||selected.secondary_genre) as Genre]||"없음"}</dd></div>
              <div><dt>캐릭터 표정</dt><dd>{expressionTones[selected.expression_tone??"auto"]}</dd></div>
              <div><dt>캐릭터 대사</dt><dd>{selected.dialogue_enabled===false?"OFF":"ON"}</dd></div>
              <div><dt>발화 자막</dt><dd>{selected.dialogue_enabled===false||selected.subtitles_enabled===false?"OFF":"ON"}</dd></div>
              <div><dt>감정·동작 효과</dt><dd>{reactionStyles[selected.reaction_style||"off"]}{selected.native_marks&&" · Higgsfield 자율 연출"}</dd></div>
              <div><dt>촬영 시작 방식</dt><dd>{shootingModes[selected.review_mode||(selected.script_review_required?"script":"auto")]}</dd></div></dl>
              <small>{selected.dialogue_enabled===false&&"내레이션도 꺼집니다. "}표현음·환경음·효과음 유지 · 배경음악 {selected.music_enabled==null?"설정 미확인":selected.music_enabled?"ON":"OFF"}
                {selected.music_enabled && " · "+(selected.music_source?musicSources[selected.music_source]:"제작 방식 기록 없음")}</small></>:
              <small>저장된 설정을 불러올 수 없습니다.</small>}
          </section>
          {selected.new_character_kind && selected.new_character_kind !== "auto" && <p>새 캐릭터 · {castingModes[selected.new_character_kind]}{selected.casting_mode==="random"?" (무작위 선택)":""}</p>}
          {selected.casting_mode==="random" && selected.new_character_kind==="auto" && <p>새 캐릭터 · 설명에 맞춘 무작위 캐스팅</p>}
          {selected.new_character_description && <p>새 캐릭터 설명 · {selected.new_character_description}</p>}
            {chargeAction==="resume" && revisable.length>0 && <div className="cw-revisions"><h4>촬영 지시 수정</h4>
              <p>{single?"전체 영상의 ":"거절된 장면의 "}{selected.rejected_frame?directionFields[selected.rejected_frame]:"첫 화면 또는 마지막 화면"} 묘사를 고쳐 주세요.{!single&&" 이어지는 장면도 함께 조정할 수 있습니다."}</p>
              {revisable.map((scene,index)=>{
                const title=clipName(single,scenes.findIndex(s=>s.id===scene.id));
                return <details key={scene.id} className="cw-options" open={index===0}><summary>{title}{index===0?" · 수정 필요":""}</summary>
                  {directionKeys.map(field=><label key={field}>{title} {directionFields[field]}
                    <textarea rows={2} maxLength={field==="positions"?300:400} value={edits[scene.id]?.[field]??scene[field]}
                      onChange={e=>{const value=e.target.value;setEdits(prior=>({...prior,[scene.id]:{...prior[scene.id],[field]:value}}));setConsent(false);}}/>
                  </label>)}
                </details>;
              })}</div>}
            {chargeAction==="regenerate"&&<><p>{single?"특정 숏만 다시 만들 수 없습니다. 영상 전체를 새로 촬영합니다.":"다시 촬영할 장면 "+(scenes.findIndex(s=>s.id===regen)+1)+"번"}</p>
              {!single&&(retakeScene?.regeneration_scope?.length??0)>1&&<small>연결된 다음 장면은 재검수합니다.</small>}
              <label>수정할 내용 (선택)<textarea ref={retakeInput} rows={2} maxLength={400} disabled={busy} value={retakeDirection}
                placeholder="예: 주인공이 오른손으로 소품을 건네는 순간을 보여주세요."
                onChange={e=>{setRetakeDirection(e.target.value);setConsent(false);}}/></label>
              {canReferencePrevious&&<label className="cw-check"><input type="checkbox" disabled={busy} checked={referencePrevious}
                onChange={e=>{setReferencePrevious(e.target.checked);setConsent(false);}}/>앞 장면 마지막 화면을 참조</label>}</>}
          {!!scenes.length && <div className="cw-scenes" data-single={single}>{scenes.map((scene,index)=>{
            const video=media(scene.video_url),preview=media(scene.preview_url);
            return <article key={scene.id} id={"cw-scene-"+scene.id} tabIndex={-1} data-selected={regen===scene.id}>
              {(video||preview)&&<button type="button" className="cw-scene-preview" aria-label={clipName(single,index)+" 미리보기"} aria-pressed={previewed?.id===scene.id}
                onClick={()=>{setPreviewScene(scene.id);document.getElementById("character-preview")?.scrollIntoView({block:"nearest"});}}>
                {preview&&<img src={preview} loading="lazy" alt=""/>}{video&&<Play size={18}/>}</button>}
              <strong>{clipName(single,index)}{phaseLabel(scene)}</strong><small>{savedFinal?"완성본에 반영":label(scene.status)}{scene.seconds?` · ${scene.seconds}초`:""}</small>
              {scene.continuity_role&&<small>{scene.continuity_role==="first_frame"?"앞 장면을 시작 화면으로 사용":"앞 장면 마지막 화면 참조"}</small>}
              {scene.caption&&<p>{scene.caption}</p>}{scene.quality_message&&<p>{scene.quality_message}</p>}
              {scene.audio_mode&&<small>{{native:"장면 자체 음성",external:"별도 음성",hybrid:"장면 음성·별도 음성"}[scene.audio_mode]}
                {scene.speech_status==="pass"?" · 발화 검수 완료":""}</small>}
              {scene.voice_continuity_status==="pitch_shift"&&<small>앞 장면과 음역 차이 감지 · 재생해 확인</small>}
              {!!scene.speech_segments?.length && <SpeechEvidence segments={scene.speech_segments}/>}
              {actions.includes("regenerate") && ["approved","review","failed"].includes(scene.status) && <button type="button" disabled={busy} aria-pressed={regen===scene.id} onClick={()=>chooseRetake(regen===scene.id?"":scene.id)}>{single?"전체 영상 재생성":"이 장면 재생성"}</button>}
            </article>;
          })}</div>}
          <div className="cw-cost">{selected.usage_calculated_usd!=null ? <>
            <span>사용량 환산 <b>{usd(selected.usage_calculated_usd)}</b></span>
            <span>미확정 견적 포함 <b>{usd(selected.project_exposure_usd)}</b></span>
            {selected.invoice_verified && <span>확인된 청구액 <b>{usd(selected.actual_usd)}</b></span>}
          </> : <><span>예상 비용 <b>{usd(selected.estimate_usd)}</b></span><span>확인된 비용 <b>{usd(selected.actual_usd)}</b></span></>}</div>
          {selected.estimate_note && chargeAction!=="approve-script" && <small>{selected.estimate_note}</small>}
          {!!Object.keys(selected.cost_categories??{}).length && <details className="cw-options"><summary>비용·진행 기록</summary>
            {Object.entries(selected.cost_categories??{}).map(([key,item])=><p key={key}>
              {{video:"영상",image:"이미지",voice:"별도 음성",director:"감독·검수"}[key]} · {item.requests}건 · 견적 포함 {usd(item.exposure)}
              {item.unresolved>0&&" · 접수 확인 중 "+item.unresolved+"건"}</p>)}
            <small>재촬영 관련 {usd(selected.retake_exposure_usd)} · 로컬 음성 인식 무료
              {selected.manual_interventions!=null&&" · 시작 후 수동 조작 "+selected.manual_interventions+"회"}</small>
          </details>}
          {actions.includes("save-captions") && selected.caption_version && <details className="cw-options">
            <summary>자막 문구 수정</summary>
            {selected.caption_lines?.map(([start,end,original],i)=><label key={i}>{start.toFixed(1)}–{end.toFixed(1)}초
              <input maxLength={400} value={subtitleValues[i]??original} disabled={busy}
                onChange={e=>setSubtitleEdit({version:selected.caption_version!,values:{...subtitleValues,[i]:e.target.value}})}/>
            </label>)}
            <button type="button" disabled={busy||!subtitleChanges.length||subtitleChanges.some(c=>!c.text)}
              onClick={()=>void run("save-captions")}>수정한 자막으로 새 버전 저장</button>
          </details>}
        </>}
      </section>
      <aside className="cw-rail">
        <section className="cw-panel cw-execution" id="cw-production" aria-label="영상 제작">
          <div className="cw-title"><h2><Clapperboard size={17}/>영상 제작</h2></div>
          {!selected ? <>
            <label>Higgsfield 모델<select value={chosenModel?.id??""} disabled={busy} onChange={e=>{
              setModel(e.target.value);
              if(e.target.value!==kling45&&!standardLengths.includes(Number(duration)))setDuration("");
            }}>
              {!chosenModel&&<option value="" disabled>영상 모델을 선택하세요</option>}
              {catalog.models.map(m=><option key={m.id} value={m.id}>{m.label}</option>)}
            </select></label>
            {chosenModel?.id===kling45 && <KlingOptions mode={klingMode} setMode={setKlingMode} duration={duration} production={production}/>}
          </> : selected.model && <small className="cw-production-model">
            {catalog.models.find(m=>m.id===selected.model)?.label??(selected.model==="auto"?"자동 선택":selected.model)}
            {selected.model===kling45 && selected.kling_mode && " · "+klingModes[selected.kling_mode]}
          </small>}
          {selected && <ProductionStatus project={selected} savedFinal={savedFinal} offline={!!pollError}/>}
          {selected?.status!=="delete_pending" && <div className="cw-title-control">
            <label className="cw-check"><input type="checkbox" aria-label="영상 상단에 제목 고정" checked={titleChoice}
              disabled={busy || (!!selected && selected.title_preference_revision===undefined)}
              onChange={e=>void changeTitle(e.target.checked)}/>상단 제목 <b>{titleChoice?"ON":"OFF"}</b></label>
            {selected?.title_for_next_edit && <small>{selected.stage==="editing"?"합성 중 · 변경은 다음 편집본에 적용":
              "현재 완성본 · 상단 제목 "+(selected.output_has_top_title?"있음":"없음")}</small>}
            {selected && selected.status==="complete" && typeof selected.output_has_top_title==="boolean" &&
              selected.output_has_top_title!==titleChoice && actions.includes("save-edit") && selected.edit_suggestion &&
              <button type="button" disabled={busy} onClick={()=>void run("save-title-edit")}>제목 설정으로 새 편집본 저장 · 무료</button>}
          </div>}
          {!selected ? <div className="cw-prepare">
            <small>{duration?duration+"초":"자동 · 최대 45초"} · {effectiveStyle==="자동"?"그림체 자동":effectiveStyle} · {productionModes[production].label} · 연출 {directingStyles[directing].short}</small>
            {synopsis.trim()&&<small>{genres[genre]}{secondaryGenre?" · "+genres[secondaryGenre]:""} · 대사 {dialogue?"ON":"OFF"}</small>}
            <button form="cw-new-story" type="submit" className="cw-primary" disabled={!synopsis.trim()||!chosenModel||busy||writing||!catalog.csrfToken}><Film size={16}/>{busy?"저장 중…":"제작 준비"}</button>
          </div> : <>
          <div className="cw-progress">
            {selected.series_name&&<strong>{[selected.series_name,...projectTeams.map(g=>g.name),selected.visual_style!=="auto"?selected.visual_style:null].filter(Boolean).join(" · ")}</strong>}
            {selected.reaction_check&&<small>효과 검수 · 확인 {selected.reaction_check.verified}곳 · 조정 {selected.reaction_check.adjusted}곳 · 생략 {selected.reaction_check.omitted}곳</small>}
            {selected.native_marks&&selected.native_marks.requested>0&&<small>Higgsfield 효과 요청 {selected.native_marks.requested}개 장면{selected.native_marks.detected?" · 영상 속 효과 감지":""}{selected.status==="complete"&&" · NewsFlow 보완 "+(selected.reaction_marks?.length||0)+"곳"}</small>}
            {!!selected.reaction_marks?.length&&<details className="cw-options"><summary>{selected.native_marks?"보완한 효과":"감정·동작 효과"} {selected.reaction_marks.length}곳</summary>
              {selected.reaction_marks.map(e=><p key={e.start}>{e.start.toFixed(2)}초 · {markLabels[e.kind]} · {e.duration.toFixed(2)}초
                {e.design&&" · "+reactionDesigns[e.design]}{e.track&&" · 움직임 추적"}{e.intensity&&" · "+["","은은하게","보통","강하게"][e.intensity]}
                {e.sync==="effect"?" · 효과음 맞춤":e.sync==="onset"?" · 원음 강세 맞춤":""}</p>)}</details>}
            {selected.audio_timing&&<details><summary>{selected.audio_timing.summary}</summary>
              {selected.audio_timing.events.filter(item=>item.warning).map((item,i)=><p key={i}>{item.warning}</p>)}</details>}
            {selected.audience?.map((a,i)=><div key={i}><strong>{a.platform} · {a.window.slice(0,2).join(" ~ ")}</strong>
              <p>{Object.entries(a.values).map(([k,v])=>k+" "+v).join(" · ")}</p></div>)}
            {step&&<div className="cw-stage-preview"><strong>{selected.message}</strong>
              {step.preview_url&&<img key={step.token} src={media(step.preview_url)} alt="촬영 전 확인할 이미지" onLoad={()=>setSeenStep(step.token)}/>}
              {step.kind==="draft"&&<small>제작된 480p 시안을 재생한 뒤 본편 제작을 결정하세요.</small>}
            </div>}
            {!step&&selected.message && <details className="cw-options" open={["error","needs_review","needs_confirmation"].includes(selected.status)||undefined}><summary>{["needs_review","error","needs_confirmation","failed","blocked"].includes(selected.status)?"멈춘 이유 보기":"상태 상세 보기"}</summary><p>{selected.message}</p></details>}
            {selected.collection_notice && <p>{selected.collection_notice}</p>}
            {actions.includes("collect") && <button type="button" disabled={busy} onClick={()=>void run("collect")}><Download size={15}/> 접수된 영상만 받기</button>}
          </div>
          {actions.includes("edit-start") && selected.editable_start && !regen &&
            <section className="cw-approval" aria-label="시작 이미지 수정">
              <h3>시작 이미지 수정</h3>
              <p>시안 1회 수정 후 검수합니다. 보류 시 승인액 안에서 같은 이미지를 한 번 더 확대 검수합니다. 촬영은 하지 않습니다.</p>
              <img src={media("/image-studio/assets/"+selected.editable_start)} alt="수정 전 시작 이미지" style={{width:"100%",maxHeight:240,objectFit:"contain"}}/>
              <label>수정할 부분<textarea rows={3} maxLength={400} value={stillNote} placeholder="바꿀 대상과 위치를 입력하세요."
                onChange={e=>{setStillNote(e.target.value);setStillConsent(false);}}/></label>
              <small>기존 작품 총한도 {usd(selected.approved_usd??0)} 이내 · 원본 보존 · 수정 후 정지</small>
              {priorReview?.token && <label className="cw-check"><input type="checkbox" checked={acceptedPrior===priorReview.token}
                onChange={e=>setAcceptedPrior(e.target.checked?priorReview.token:"")}/>이전 Claude 요청 {priorReview.count}건(최대 {usd(priorReview.held_usd)})을 보존하고 현재 작품만 진행합니다.</label>}
              <label className="cw-check"><input type="checkbox" checked={stillConsent} onChange={e=>{setStillConsent(e.target.checked);setConsent(false);}}/>참조 이미지 전송과 이미지 수정·검수 비용에만 동의합니다.</label>
              <button type="button" className="cw-primary" disabled={busy||!stillConsent||!stillNote.trim()||!(Number(selected.approved_usd)>0)||!!(priorReview?.token && acceptedPrior!==priorReview.token)}
                onClick={()=>void run("edit-start")}>시작 이미지만 수정</button>
            </section>}
          {chargeAction && <section className="cw-approval"><h3>{chargeAction==="regenerate"?clipName(single,scenes.findIndex(sc=>sc.id===regen))+" 재생성 승인":auditOnly?"전체 대본 검토":scriptOnly?"대본 생성":beforeImage?"촬영 전 이미지 준비":step?"다음 단계 확인":chargeAction==="approve-script"?"대본 확인 후 촬영":"제작 승인"}</h3>
            {scriptOnly && <small>{auditOnly?"저장한 대본의 소품·의상·동작 연결을 검토합니다. 촬영은 대본 확인 후 시작합니다.":"Claude가 대본을 작성합니다. 대본을 확인한 뒤 촬영을 시작할 수 있습니다."}</small>}
            {chargeAction==="regenerate"&&retakeScene&&<>
              <p>{single?"모든 숏을 포함해 영상 전체를 다시 생성합니다.":retakeScene.quality_message||retakeDirection.trim()||"선택한 장면을 새로 촬영합니다."}</p>
              <small>{retakeScene.previous_video_quote?"직전 영상 견적 기준 추가 약 "+usd(retakeScene.previous_video_quote):"추가 영상비 미확정"} · 이미지 및 검수 비용 별도</small>
              {selected.edit_suggestion&&<a href="#cw-local-edit">추가 비용 없이 기존 촬영분 편집하기</a>}
            </>}
            {chargeAction==="approve-script" && <a href="#cw-story-script">{selected.production_mode==="auto"?"이야기와 영상 대본 읽기":selected.production_mode==="storyboard"?"스토리보드와 대본 읽기":"장면별 대본 읽기"}</a>}
            {listen && <div>
              <strong>{clipName(single,listen.number-1)} · 원본 음향 확인</strong>
              <audio key={listenKey} controls preload="metadata" style={{width:"100%"}} src={media(scenes.find(s=>s.id===listen.scene_id)?.video_url)||undefined}/>
              <label className="cw-check"><input type="checkbox" checked={confirmedAudio===listenKey}
                onChange={e=>{setConfirmedAudio(e.target.checked?listenKey:"");setConsent(false);}}/>직접 듣고 대사가 없는 것을 확인했습니다. 원본 음향을 유지합니다.</label>
            </div>}
            {board && <div>
              <strong>{clipName(single,board.number-1)} · 보류된 {board.source.endsWith(":start")?"시작":"종료"} 이미지</strong>
              <p>{scenes.find(s=>s.id===board.scene_id)?.quality_message}</p>
              <img key={boardKey} src={media(scenes.find(s=>s.id===board.scene_id)?.preview_url)||undefined}
                style={{display:"block",maxWidth:"100%",height:180,objectFit:"contain",margin:"8px auto"}}
                alt="촬영에 사용할 보류 이미지" onLoad={()=>setSeenStill(boardKey)} onError={()=>setSeenStill("")}/>
              <label className="cw-check"><input type="checkbox" checked={acceptedStill===boardKey} disabled={seenStill!==boardKey}
                onChange={e=>{setAcceptedStill(e.target.checked?boardKey:"");setConsent(false);}}/>검수 의견과 이미지를 확인했습니다. 이 이미지를 그대로 사용합니다.</label>
              {actions.includes("confirm-start") && <button type="button" disabled={busy||!stillReady}
                onClick={()=>void run("confirm-start")}>이 시안만 확정 · 비용 및 촬영 없음</button>}
            </div>}
            {selected.estimate_usd!=null && <small>작품 예상 비용 {usd(selected.estimate_usd)}</small>}
            {chargeAction==="approve-script" && (selected.estimate_note || selected.estimate_usd==null) &&
              <small>{selected.estimate_note || "작품 예상 비용 미확정 · 촬영 요청 전 영상 견적을 확인합니다."}</small>}
            <label>이 작품의 총비용 상한 (USD)<input type="number" inputMode="decimal" min="0" step="any" value={ceiling} onChange={e=>{setCeiling(e.target.value);setConsent(false);}}/></label>
            {(chargeAction==="start"||chargeAction==="resume"||chargeAction==="approve-script") && priorReview?.token && <label className="cw-check"><input type="checkbox" checked={acceptedPrior===priorReview.token} onChange={e=>setAcceptedPrior(e.target.checked?priorReview.token:"")}/>다른 작품의 Claude 요청 {priorReview.count}건(최대 US${priorReview.held_usd})을 보존하고 이 작품에 입력한 금액만 추가로 사용합니다.</label>}
            <label className="cw-check"><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>{auditOnly?"Claude 대본 검토 비용에 동의합니다.":scriptOnly?"Claude 대본 생성 비용에 동의합니다.":beforeImage?"대본을 확인했고 촬영 전 이미지 등 준비 비용에 동의합니다.":chargeAction==="approve-script"?"대본을 확인했고 남은 상한 내 이미지·영상 제작에 동의합니다.":"줄거리와 참조 자료 전송 및 상한 내 유료 제작에 동의합니다."}</label>
            <button className="cw-primary" type="button" disabled={busy||!consent||!stillReady||Number(ceiling)<=0||!Number.isFinite(Number(ceiling))||(chargeAction==="resume"&&!canRevise)||((chargeAction==="start"||chargeAction==="resume"||chargeAction==="approve-script")&&!!priorReview?.token&&acceptedPrior!==priorReview.token)} onClick={()=>void run(chargeAction)}>
              <Play size={16}/>{busy?"접수 중…":step?({image:"시작 화면 확인 · 촬영",draft:"시안 확인 · 본편 제작",editing:"촬영분 확인 · 합성"})[step.kind]:beforeImage?"대본 확인 · 시작 이미지 준비":board?"이 이미지로 촬영 계속":chargeAction==="regenerate"?(single?"전체 영상 다시 만들기":"선택 장면 재생성"):auditOnly?"대본 검토 이어가기":scriptOnly?(chargeAction==="resume"?"대본 생성 이어가기":"AI 대본 만들기"):chargeAction==="resume"?"이어서 제작":chargeAction==="approve-script"?"이 대본으로 영상 제작":"자동 제작 시작"}</button>
          </section>}
          {actions.includes("pause") && <button type="button" disabled={busy} onClick={()=>void run("pause")}><Pause size={15}/> 일시정지</button>}
          </>}
        </section>
        {selected && <section className="cw-panel cw-preview" id="character-preview" aria-label="영상 미리보기">
          <div className="cw-title"><h2><Film size={17}/>미리보기</h2>
            {(previewVideo||previewImage)&&<span>{previewLabel}</span>}</div>
          {(previewVideo||previewImage) ? <div className="cw-screen">{previewVideo?
            <video key={previewVideo} controls playsInline preload="metadata" poster={showFinal&&selected.cover_selected?media(selected.cover_urls?.[selected.cover_selected]):previewImage} src={previewVideo} aria-label={previewLabel}/>:
            <img src={previewImage} alt={previewLabel}/>}</div>:
            <div className="cw-preview-wait"><Film size={22}/><span>{single?"영상을 기다리는 중":"첫 장면을 기다리는 중"}</span></div>}
          {(availablePreviews.length+(movie?1:0)>1 || (!!movie&&!savedFinal)) && <label className="cw-preview-select">재생할 영상
            <select value={showFinal?"final":!savedFinal&&!previewScene?"":previewed?.id??""} onChange={e=>setPreviewScene(e.target.value)}>
              {!savedFinal&&<option value="">{single?"제작 중인 영상":"현재 제작 장면 따라보기"}</option>}
              {movie&&<option value="final">{finalLabel}</option>}{availablePreviews.map(s=><option value={s.id} key={s.id}>{clipName(single,scenes.indexOf(s))}{media(s.video_url)&&phaseLabel(s)}</option>)}
            </select></label>}
          {movie && <div className="cw-downloads"><a href={movie} download><Download size={15}/>{savedFinal?"완성 MP4 저장":"이전 완성 MP4 저장"}</a>
            {Object.entries(selected.caption_urls??{}).map(([kind,path])=>{const url=media(path);
              return url&&<a key={kind} href={url} download>자막 {kind.toUpperCase()}</a>;})}</div>}
          {savedFinal&&selected.cover_version&&<CoverPicker key={selected.id+selected.cover_version} project={selected} disabled={busy} choose={chooseCover}/>}
          {selected.music_remix_available && actions.includes("save-edit") &&
            <button type="button" disabled={busy} onClick={()=>void run("save-music-edit")}>배경음악 선명하게 · 무료</button>}
          {!!selected.previous_outputs?.length && <details className="cw-options"><summary>이전 완성본</summary>
            {selected.previous_outputs.map(version=>{const url=media(version.url);return url&&<a key={url} href={url} download>{version.generation}차 완성본 저장</a>;})}
          </details>}
        </section>}
        {selected && actions.includes("save-edit") && selected.edit_suggestion && <section id="cw-local-edit" className="cw-panel cw-postedit">
            <h3>{single?"받은 영상으로 편집":"받은 장면으로 편집"}</h3>
            <p>{single?"영상 1편":chosenEdit?.scenes.length+"개 장면"} · {customEdit?.name??(useLatest&&selected.latest_edit?"최근 촬영분":"추천 편집안")} · 추가 API 비용 없음</p>
            {selected.latest_edit&&!customEdit&&<div><label className="cw-check"><input type="checkbox" checked={useLatest} disabled={busy}
              onChange={e=>setUseLatest(e.target.checked)}/>최근 촬영분으로 편집</label>
              {!!selected.latest_edit_unreviewed?.length && <small>최근 촬영분 중 검수 미완료 · {selected.latest_edit_unreviewed.map(key=>clipName(single,scenes.findIndex(s=>s.id===key))).join(", ")}</small>}</div>}
            <details className="cw-options"><summary>다른 편집안 불러오기</summary>
              <label>검토할 편집안 파일<input type="file" accept=".json,application/json" disabled={busy} onChange={async e=>{
                const file=e.currentTarget.files?.[0], projectId=selected.id;setCustomEdit(null);setEditFileBlocked(Boolean(file));setError("");
                if(!file)return;
                try {
                  if(file.size>48_000)throw Error();
                  const recipe=JSON.parse(await file.text());
                  if(!Array.isArray(recipe?.scenes)||!Array.isArray(recipe.voices)||recipe.scenes.length!==scenes.length||
                     !recipe.scenes.every((cut:EditRecipe["scenes"][number],i:number)=>cut?.id===scenes[i].id&&Array.isArray(cut.segments)))throw Error();
                  if(focusId.current===projectId){setCustomEdit({name:file.name,recipe});setEditFileBlocked(false);}
                } catch {if(focusId.current===projectId)setError("이 작품의 장면 순서에 맞는 편집안 JSON 파일을 선택하세요.");}
              }}/></label>
            </details>
            <button type="button" disabled={busy||editFileBlocked} className="cw-primary" onClick={()=>void run("save-edit")}><Film size={16}/> {busy?"편집본 저장 중…":"검토한 편집본 저장"}</button>
          </section>}
      <section className="cw-panel cw-projects"><div className="cw-title"><h2><FolderOpen size={17}/>내 작품</h2></div>
        {!catalog.projects.length && <p>저장된 작품이 없습니다.</p>}
        {catalog.projects.map(row=>{
          const item=selected?.id===row.id && (selected.updated_at??"")>=(row.updated_at??"")?selected:row;
          return <div className="cw-project-row" key={row.id}>
            <button type="button" disabled={busy} aria-pressed={row.id===id} onClick={()=>{if(row.id!==id)select(row);}}>
              <strong>{row.title}</strong><small>{label(item.status)}</small></button>
            <button type="button" className="cw-delete-button" aria-label={row.title+" 삭제"}
              title={item.delete_block_reason||"작품 삭제"}
              disabled={busy||item.can_delete!==true||!item.updated_at||!catalog.csrfToken}
              onClick={()=>{setRemoveError("");setRemovedNotice("");setRemoveTarget(item);}}><Trash2 size={16}/></button>
          </div>;
        })}
        <Archive/>
      </section></aside>
    </div>}
    <dialog ref={removeDialog} className="cw-delete-dialog" aria-labelledby="cw-delete-heading"
      onCancel={e=>{e.preventDefault();if(!busy)setRemoveTarget(null);}}>
      {removeTarget&&<><h2 id="cw-delete-heading">작품을 완전히 삭제할까요?</h2>
        <strong>{removeTarget.title}</strong>
        <p>줄거리·촬영본·편집본·자막을 영구 삭제합니다. 공용 캐릭터와 이미지 보관함, 별도로 저장한 사본은 유지됩니다.</p>
        {removeError&&<p className="cw-error" role="alert">{removeError}</p>}
        <div><button autoFocus type="button" disabled={busy} onClick={()=>setRemoveTarget(null)}>{removeError?"닫기":"취소"}</button>
          <button className="cw-delete-confirm" type="button" disabled={busy||!!removeError} onClick={()=>void deleteProject()}>{busy?"삭제 중…":"완전 삭제"}</button></div></>}
    </dialog>
  </main>;
}
