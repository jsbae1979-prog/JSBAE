import { VideoCovers } from "../VideoCovers";
import { useEffect, useRef, useState } from 'react';
import type { Controller } from './shared';
import SynopsisAssistant from './SynopsisAssistant';

type MotionMark = {at:number; label:string};
type Job = { musicPrompt?:string; orderMarks?:MotionMark[]; nativeSound?:boolean; id?: string; state?: string; quote?: string; quoteHash?: string; url?: string; failurePhase?: string; failureReason?: string;
  editedMarks?:boolean; scenes?: {position:number; state:string; observed?:string; checkedAt?:string; submittedAt?:string; url?:string}[] };
type Model = {audio?:{native:boolean};id:string; label:string; duration_values:number[]; default_resolution:string};

function MotionReview({url, marks, edited}:{url:string; marks?:MotionMark[]; edited?:boolean}) {
  const player = useRef<HTMLVideoElement>(null);
  function seek(at:number) {
    const video = player.current;
    if (!video) return;
    video.pause();
    video.currentTime = at;
  }
  return <>
    <video ref={player} controls playsInline src={url} preload="metadata"/>
    {!!marks?.length && <div role="group" aria-label="동작 순서 확인">
      <small>{edited?'편집본':'연출 계획'} · 시간을 누르면 해당 장면으로 이동합니다.</small>
      <div style={{display:"grid",gridTemplateColumns:"repeat(2,minmax(0,1fr))",gap:6,marginBlock:6}}>
        {marks.map(mark=><button key={mark.at} type="button" style={{whiteSpace:"normal",height:"auto"}}
          onClick={()=>seek(mark.at)}>{mark.at}초 · {mark.label}</button>)}
      </div>
    </div>}
  </>;
}

// Split only a labelled music note. Leave the stored image prompt untouched.
function initialBrief(topic:string) {
  const raw=topic.trim();
  const match=/[（(]\s*((?:배경\s*음악|브금|bgm|background music)[^()（）]*|[^()（）]*(?:bgm|배경\s*음악))\s*[）)]/iu.exec(raw)
    ?? /(?:^|[\r\n]+|(?<=[.!?。])\s*|[,;]\s*|\s+(?=(?:배경\s*음악|bgm)\s*[:：]))((?:배경\s*음악|브금|bgm|background music)(?:\s*[:：=-]\s*|[은는을를]\s*|\s+)[^\r\n]+)/iu.exec(raw);
  if(!match)return {story:raw,music:""};
  const story=(raw.slice(0,match.index).trimEnd()+" "+raw.slice(match.index+match[0].length).trimStart()).trim();
  const music=match[1].replace(/^(?:배경\s*음악|브금|bgm|background music)\s*(?:[은는을를]|[:：=-])?\s*/iu,"").trim();
  if(!music||!story)return {story:raw,music:""};
  return {story,music:/^(?:없|끄|꺼|빼|금지|제외|off\b|none\b)/iu.test(music)?"":music};
}

export default function ImageMotionPanel({c, draftId, topic, expanded}:{c:Controller;draftId:number;topic:string;expanded:boolean}) {
  const base=`/api/image-studio/${draftId}`;
  const [job,setJob]=useState<Job>({}), [catalog,setCatalog]=useState<any>(null), [model,setModel]=useState('');
  const [executionEnabled,setExecutionEnabled]=useState(false);
  const [initial]=useState(()=>initialBrief(topic));
  const [musicPrompt,setMusicPrompt]=useState(initial.music);
  const [backgroundMusic,setBackgroundMusic]=useState(!!initial.music);
  const musicTooLong=backgroundMusic && musicPrompt.trim().length>300;
  const budget=String(catalog?.imageVideoLimitUsd??'');
  const [prompt,setPrompt]=useState(initial.story);
  const [writing,setWriting]=useState(false);
  function editStory(value:string){setPrompt(value);requestId.current='';setError('');}
  function editMusic(enabled:boolean,value:string){
    setMusicPrompt(value);setBackgroundMusic(enabled);requestId.current='';setError('');
  }
  const [busy,setBusy]=useState(false), [error,setError]=useState('');
  const [checking,setChecking]=useState(false), [checkedAt,setCheckedAt]=useState(''), [loaded,setLoaded]=useState(false);
  const [pollPaused,setPollPaused]=useState(false);
  const locked=useRef(false), requestId=useRef('');
  const labels:Record<string,string>={script_review:'견적 확인 전',quoted:'견적 확인 완료',generating:'영상 생성 중',
    scene_review:'장면 확인 필요',submission_unknown:'전송 결과 확인 필요',status_or_download_failed:'상태 조회 또는 파일 저장 실패',clips_review:'원본 미리보기 · 문구 보정 전',completed:'영상 저장 완료',prepare_failed:'견적 확인 실패',partial_failed:'일부 장면 실패',
    unknown:'결과 확인 필요',compose_failed:'영상 저장 실패'};
  async function read(url:string) {
    const response=await fetch(url,{credentials:'same-origin',cache:'no-store'});
    if(!response.ok) throw Error('영상 작업 상태를 불러오지 못했습니다.');
    return response.json();
  }
  useEffect(()=>{
    let alive=true; setJob({});setError('');requestId.current='';
    const params=new URLSearchParams(location.search);
    const requested=params.get('motion');
    const specific=String(draftId)===params.get('draft_id') && /^[a-f0-9]{32}$/.test(requested??'');
    const jobUrl=base+'/video-ai';
    Promise.all([read(jobUrl), specific ? read(jobUrl+'/'+requested) : null])
      .then(([latest, record])=>{if(alive){setLoaded(true);setJob(record??latest);setExecutionEnabled(latest.executionEnabled===true);}})
      .catch(()=>{if(alive)setError('저장된 영상 상태를 불러오지 못했습니다.');});
    return ()=>{alive=false;};
  },[base]);
  useEffect(()=>{
    if(!expanded)return;
    let alive=true;
    read('/api/studio/video-models').then(v=>{
      if(!alive)return;
      setCatalog(v);
      const available=(v.modelsDetailed??[]).filter((x:Model)=>x.duration_values?.includes(15) && x.audio?.native);
      setModel(available.find((x:Model)=>x.id===v.defaults?.video_model)?.id??available[0]?.id??'');
    }).catch(()=>{if(alive)setError('영상 모델 설정을 불러오지 못했습니다.');});
    return ()=>{alive=false;};
  },[expanded]);
  async function post(url:string,values:Record<string,string>) {
    const body=new URLSearchParams({csrf_token:c.view?.csrfToken??'',...values});
    const r=await fetch(url,{method:'POST',credentials:'same-origin',headers:{Accept:'application/json'},body});
    const data=await r.json().catch(()=>({}));if(!r.ok)throw Error(data.detail??data.error??'작업 상태를 확인하세요.');return data;
  }
  async function run(task:()=>Promise<void>) {
    if(locked.current)return;locked.current=true;setBusy(true);setError('');
    try{await task()}catch(e){setError(e instanceof Error?e.message:'작업을 확인하세요.');}
    finally{locked.current=false;setBusy(false)}
  }
  async function prepare(quoteOnly=false){await run(async()=>{
    if(musicTooLong)throw Error('배경음악 요청은 300자 이내로 작성해 주세요.');
    const chosen:Model|undefined=(catalog?.modelsDetailed??[]).find((x:Model)=>x.id===model);
    if(!chosen?.audio?.native||!Number.isFinite(Number(budget))||Number(budget)<=0)throw Error('설정에서 작업당 영상 한도를 확인하세요.');
    if(!requestId.current)requestId.current=crypto.randomUUID().replaceAll('-','');
    const settings={...catalog.defaults,video_model:chosen.id,native_resolution:chosen.default_resolution,
      duration:15,clip_seconds:15,sound:'on'};
    const created=await post(`${base}/video-ai`,{prompt:prompt.trim(),budget,background_music:String(backgroundMusic),
      music_prompt:backgroundMusic?musicPrompt.trim():"",
      settings:JSON.stringify(settings),request_id:requestId.current,reviewed:'true'});
    setJob(created);
    try {await post(`/character/${created.id}/prepare`,{consent:'true',reviewed:'true'});
      const status=await fetch(`${base}/video-ai/${created.id}`,{credentials:'same-origin'});
      if(!status.ok)throw Error('견적 상태를 확인하세요.');
      const quoted=await status.json();setJob(quoted);
      if(!quoteOnly&&quoted.state==='quoted'&&quoted.quoteHash){
        if(!String(quoted.quote??'').trim()||!Number.isFinite(Number(quoted.quote))||Number(quoted.quote)>Number(budget))throw Error('작업당 한도를 초과하거나 견적을 확인할 수 없습니다.');
        await post(`/character/${created.id}/submit`,{consent:'true',quote_hash:quoted.quoteHash});
        const updated=await fetch(`${base}/video-ai/${created.id}`,{credentials:'same-origin'});
        if(!updated.ok)throw Error('영상 생성 요청 후 상태 조회에 실패했습니다.');setJob(await updated.json());
      }}
    catch(e){const status=await fetch(`${base}/video-ai/${created.id}`,{credentials:'same-origin'});
      if(status.ok)setJob(await status.json());throw e;}
  })}
  async function action(kind:string, extra:Record<string,string>={}){await run(async()=>{
    if(!job.id)throw Error('영상 작업을 확인하세요.');
    if(kind==='check')setChecking(true);
    try {await post(`/character/${job.id}/${kind==='quote'?'prepare':kind}`,extra);}
    catch(e){if(kind==='check')setPollPaused(true);throw e;}
    finally {
      try {
        const next=await read(`${base}/video-ai/${job.id}`);
        setJob(next);
        if(kind==='check')setCheckedAt(new Date().toLocaleTimeString('ko-KR'));
      } catch(e){setPollPaused(true);throw e;}
      finally{setChecking(false);}
    }
  })}
  const scenes=job.scenes??[];
  const pending=scenes.some(s=>['submitted','downloading'].includes(s.state));
  const current=scenes.find(s=>s.state==='submitted');
  const elapsed=Math.floor((Date.parse(current?.checkedAt??'')-Date.parse(current?.submittedAt??''))/1000);
  const canCheck=pending && ['generating','scene_review','submission_unknown','status_or_download_failed','partial_failed'].includes(job.state??'');
  useEffect(()=>{
    if(!canCheck || pollPaused || job.state!=='generating')return;
    const timer=window.setInterval(()=>void action('check',{consent:'true'}),20000);
    return ()=>window.clearInterval(timer);
  },[job.id,job.state,canCheck,pollPaused]);
  const lastCheck=checkedAt || scenes.map(s=>s.checkedAt).filter(Boolean).sort().at(-1);
  const states:Record<string,string>={submitted:'공급사 접수',downloading:'다운로드 중',downloaded:'저장 완료',failed:'생성 실패',nsfw:'공급사 제한',canceled:'취소됨',unknown:'전송 결과 불명',not_sent:'미전송',queued:'공급사 대기열',in_progress:'공급사 생성 중'};
  if(!expanded && !job.id && !error)return null;
  return <section className="easy-panel" aria-label="이미지로 영상 만들기">
    <h3>이미지로 영상 만들기</h3>
      {!job.id && <p>영상 제작 시 Higgsfield에 이미지와 줄거리를 보냅니다. 내레이션은 한국어가 기본입니다. API 비용이 발생합니다.</p>}
      {loaded && !job.id && <div style={{display:"grid",gap:8,marginBlock:10}}>
        <label style={{display:"grid",gap:6}}>영상 줄거리
          <textarea rows={4} maxLength={2000} disabled={busy} value={prompt} onChange={e=>editStory(e.target.value)}
            style={{width:"100%",boxSizing:"border-box",resize:"vertical"}} placeholder="이미지에서 어떤 일이 일어나나요?"/>
        </label>
        <SynopsisAssistant csrf={c.view?.csrfToken??""} disabled={busy} pending={writing} onPending={setWriting}
          brief={{studio:"image",idea:prompt.trim(),image_topic:initial.story,seconds:15}} onApply={editStory}/>
      </div>}
      {expanded && catalog && (!budget||Number(budget)<=0)&&<p><a href="/studio/settings">설정에서 작업당 영상 한도를 정해 주세요.</a></p>}
      {loaded && !executionEnabled&&<p>현재 AI 영상 실행 연결을 사용할 수 없습니다. 연결 상태를 확인하세요.</p>}
      {!loaded && !error && <p role="status">저장된 영상 확인 중…</p>}
      {expanded && loaded && catalog && !job.id && !model && <p>소리를 지원하는 15초 영상 모델 연결을 확인하세요.</p>}
      {loaded && !job.id && <div style={{display:"grid",gap:6,marginBlock:10}}>
        <label style={{display:"flex",alignItems:"center",gap:8}}>
          <input type="checkbox" style={{width:"auto"}} checked={backgroundMusic} disabled={busy}
            onChange={e=>editMusic(e.target.checked,musicPrompt)}/>주제에 맞는 배경음악 생성
        </label>
        <label style={{display:"grid",gap:6}}>배경음악 요청
          <textarea rows={2} maxLength={300} disabled={busy} value={musicPrompt}
            onChange={e=>editMusic(backgroundMusic||!!e.target.value.trim(),e.target.value)}
            style={{width:"100%",boxSizing:"border-box",resize:"vertical"}}
            placeholder="예) 따뜻한 일렉트릭 피아노와 잔잔한 리듬의 밝은 재즈"/>
        </label>
        <small style={{display:"flex",justifyContent:"space-between",gap:8}}>
          <span>{!backgroundMusic?(musicPrompt.trim()?"음악 꺼짐 · 입력한 요청은 전송하지 않습니다.":"입력하면 배경음악이 켜집니다.")
            :musicPrompt.trim()?"줄거리를 다시 생성해도 유지됩니다.":"Higgsfield가 장면에 맞는 음악을 정합니다."}</span>
          <span>{musicPrompt.length}/300</span>
        </small>
        {musicTooLong&&<small role="alert">배경음악 요청을 300자 이내로 줄여 주세요.</small>}
      </div>}
      {job.id&&job.musicPrompt&&<p style={{overflowWrap:"anywhere"}}>배경음악 요청 · {job.musicPrompt}</p>}
      {loaded && !job.id&&<button type="button" disabled={busy||writing||!prompt.trim()||!executionEnabled||!model||!budget||Number(budget)<=0} onClick={()=>void prepare(true)}>이미지 전송 · 견적만 확인</button>}
      {loaded && !job.id&&<button type="button" disabled={busy||writing||!prompt.trim()||!executionEnabled||!model||!budget||Number(budget)<=0} onClick={()=>void prepare()}>{busy?'영상 준비 중…':'AI 영상 만들기'}</button>}
      {job.id&&<><p>작업 상태: {labels[job.state??'']??'상태 확인 필요'} {job.quote&&`· 견적 US$${job.quote}`}</p>
      {job.state==='prepare_failed'&&job.failurePhase&&<p>{({connection:'영상 공급사 연결',image_upload:'이미지 전달',quote:'영상 견적'} as Record<string,string>)[job.failurePhase]} 단계에서 문제가 발생했습니다. 이전 요청을 확인하고 다시 준비해 주세요.</p>}
      {job.state==='prepare_failed'&&job.failureReason&&<p>{({unsupported_response:'공급사가 보낸 견적 형식을 확인할 수 없습니다. 비용을 추측하지 않았습니다.',video_ai_key_missing:'영상 공급사 연결 설정을 확인하세요.',video_ai_auth_failed:'영상 공급사의 인증을 확인하세요.',video_ai_credits:'영상 공급사의 잔액 또는 모델 이용 권한을 확인하세요.',video_ai_bad_input:'선택한 모델이 요청 설정을 받지 않았습니다.',video_ai_bad_model:'선택한 영상 모델을 공급사에서 확인할 수 없습니다.',video_ai_rate_limited:'공급사 요청 한도에 도달했습니다. 잠시 뒤 다시 확인하세요.',video_ai_unavailable:'영상 공급사에 일시적인 문제가 발생했습니다.',video_ai_bad_response:'영상 공급사의 응답을 확인할 수 없습니다.'} as Record<string,string>)[job.failureReason]}</p>}
      {job.state==='prepare_failed'&&<button type="button" disabled={busy} onClick={()=>{setJob({});requestId.current='';setError('');}}>다시 준비하기</button>}
      {job.state==='script_review'&&<button type="button" disabled={busy||!executionEnabled} onClick={()=>void action('quote',{consent:'true',reviewed:'true'})}>이미지 전송 · 견적 확인</button>}
      {job.state==='quoted'&&<button type="button" disabled={busy||!executionEnabled||!job.quoteHash} onClick={()=>void action('submit',{consent:'true',quote_hash:job.quoteHash??''})}>견적 확인 · AI 영상 생성</button>}
      {!!scenes.length && <div role="status" aria-live="polite">
        <strong>장면 {scenes.filter(s=>s.state==='downloaded').length}/{scenes.length}개 저장</strong>
        {scenes.map(s=><p key={s.position}>장면 {s.position} · {states[s.state==='submitted' && s.observed ? s.observed : s.state] ?? '처리 대기'}</p>)}
        {elapsed>=0 && <p>접수 후 {Math.floor(elapsed/60)}분 {elapsed%60}초 경과{elapsed>=300 && ' · 기존 요청 확인 중'}</p>}
        {lastCheck && <small>마지막 상태 확인 {lastCheck.includes('T') ? new Date(lastCheck).toLocaleTimeString('ko-KR') : lastCheck}</small>}
      </div>}
      {canCheck && <button type="button" disabled={busy} onClick={()=>{setPollPaused(false);void action('check',{consent:'true'});}}>{checking?'공급사 상태 확인 중…':'영상 진행 상태 확인'}</button>}
      {!job.url && job.scenes?.map(s=>s.url&&<div key={s.position}><MotionReview url={s.url} marks={job.orderMarks}/><a href={`${s.url}?download=true`} download>보정 전 원본 저장</a></div>)}
      {job.nativeSound===false && <small>이 영상은 무음으로 생성됐습니다.</small>}
      {job.state==='clips_review'&&<button type="button" disabled={busy} onClick={()=>void action('render',{reviewed:'true'})}>검토 완료 · 문구 확인 후 최종 저장</button>}
      {job.url&&<><MotionReview url={job.url} marks={job.orderMarks} edited={job.editedMarks}/><a href={`${job.url}?download=true`} download>완성 영상 저장</a></>}
      {['completed','clips_review'].includes(job.state??'') && <VideoCovers url={job.url||job.scenes?.[0]?.url}/>}
      {['completed','clips_review'].includes(job.state??'') && expanded &&<button type="button" disabled={busy} onClick={()=>{setJob({});requestId.current='';}}>새 영상 만들기</button>}</>}
    {error&&<p role="alert">{error} 자동 재요청하지 않습니다.</p>}
  </section>
}
