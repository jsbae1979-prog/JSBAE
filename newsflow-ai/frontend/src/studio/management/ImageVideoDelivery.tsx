import { useCoverName } from "../VideoCovers";
import { useState, useEffect, useRef } from "react";
import { youtubeChannelName } from "./youtubeChannels";
import { Panel, PlatformIcon } from "./shared";
import type { Item } from "../contracts";

export default function ImageVideoDelivery({project,form,csrf,selectTarget}:{project:Item;form:Item;csrf:string;selectTarget:(platform:string)=>void}) {
  const [accounts,setAccounts]=useState<Item[]>([]), [jobs,setJobs]=useState<Item[]>([]);
  const [sha,setSha]=useState(""), [target,setTarget]=useState(""), [account,setAccount]=useState("");
  const [due,setDue]=useState(""), [privacy,setPrivacy]=useState("private"), [audience,setAudience]=useState("");
  const [busy,setBusy]=useState(false), [error,setError]=useState(""), [approved,setApproved]=useState("");
  const lock=useRef(false), alive=useRef(true);
  const api="/api/studio/image-video-posts", query="?project="+encodeURIComponent(project.id);
  const copy={title:form.title??project.title,description:form.description??"",
    hashtags:String(form.hashtags??"").trim().split(/\s+/).filter(Boolean).map(t=>"#"+t.replace(/^#+/,""))};
  const cover=useCoverName(project);
  const fingerprint=JSON.stringify([project.id,sha,target==="youtube"?cover:"",target,account,copy,due,audience,privacy]);
  const destinations:Record<string,string>={youtube:"YouTube Shorts",instagram:"Instagram Reels",facebook:"Facebook Reels",tiktok:"TikTok"};
  useEffect(()=>{
    const abort=new AbortController(); alive.current=true;
    fetch(api+query,{signal:abort.signal,cache:"no-store"}).then(async r=>{
      const v=await r.json(); if(!r.ok)throw Error(v.detail||"게시 정보를 읽을 수 없습니다.");
      setAccounts(v.accounts);setJobs(v.jobs);setSha(v.sha);
    }).catch(e=>{if(!abort.signal.aborted)setError(e.message);});
    return ()=>{alive.current=false;abort.abort();};
  },[query]);
  const pending=jobs.some(j=>["queued","sending","processing"].includes(j.status)||(j.platform==="youtube" && /표지 (영상 처리 후|썸네일 전송)/.test(j.message)));
  useEffect(()=>{
    if(!pending)return;
    const abort=new AbortController();
    const timer=setInterval(async()=>{try {
      const r=await fetch(api+query+"&history_only=true",{signal:abort.signal,cache:"no-store"});
      if(r.ok){const data=await r.json();if(!abort.signal.aborted)setJobs(data.jobs);}
    }catch{}},5000);
    return ()=>{abort.abort();clearInterval(timer);};
  },[pending,query]);
  const destinationsFor=(platform:string)=>accounts.filter(a=>a.platform===platform && (platform==="youtube"?a.channel_id:!a.expired));
  const choices=destinationsFor(target);
  const eligible=choices.filter(a=>!a.expired);
  function choose(p:string){
    setTarget(p);selectTarget(p);
    const opts=destinationsFor(p);
    setAccount(opts.length===1&&!opts[0].expired?String(opts[0].id):"");
    setApproved("");
  }
  async function submit(cancelId?:number){
    if(lock.current)return;lock.current=true;setBusy(true);setError("");
    try{
      const body=new URLSearchParams({csrf_token:csrf});
      if(!cancelId)Object.entries({project:project.id,sha,platform:target,account,metadata:JSON.stringify(copy),due,audience,privacy,consent:"true"}).forEach(([k,v])=>body.set(k,String(v)));
      const r=await fetch(cancelId?api+"/"+cancelId+"/cancel":api,{method:"POST",body});
      const data=await r.json();if(!r.ok)throw Error(typeof data.detail==="string"?data.detail:"게시 요청을 확인하세요.");
      if(alive.current){if(cancelId)setJobs(old=>old.map(j=>j.id===cancelId?{...j,status:"cancelled",message:"예약 취소됨"}:j));else setJobs(data.jobs);setApproved("");}
    }catch(e){if(alive.current)setError(e instanceof Error?e.message:"게시 결과를 확인하세요.");}
    finally{lock.current=false;if(alive.current)setBusy(false);}
  }
  return <Panel title={project.kind==="character"?"캐릭터 쇼츠 게시":"이미지 영상 게시"}>
    <div className="mg-publish-platforms">{Object.entries(destinations).map(([p,label])=><article className="publish-choice" key={p}>
      <label className="publish-choice-option"><PlatformIcon id={p}/><strong>{label}</strong>
      <input type="radio" name="image-video-platform" checked={p===target} onChange={()=>choose(p)}/></label>
      <small>{accounts.filter(a=>a.platform===p).map(a=>(p==="youtube"?youtubeChannelName(a):a.label)+(a.expired?" · 게시 권한 만료, 다시 연결":"")).join(", ")||(p==="tiktok"?"계정 연결 · 바로 게시":"계정 연결 필요")}</small></article>)}</div>
    {target&&target!=="tiktok"&&!choices.length&&<a href="/studio/settings">게시 계정 연결</a>}
    {(choices.length>1||(target==="youtube"&&choices.length>0))&&<label>{target==="youtube"?"게시할 YouTube 채널":"게시 계정"}<select value={account} onChange={e=>{setAccount(e.target.value);setApproved("");}}><option value="">{target==="youtube"?"채널 선택":"계정 선택"}</option>
      {choices.map(a=><option value={a.id} key={a.id} disabled={!!a.expired}>{target==="youtube"?youtubeChannelName(a):a.label}{a.expired?" · 재연결 필요":""}</option>)}</select></label>}
    {target==="youtube"&&choices.filter(a=>a.expired).map(a=><a key={a.id} href="/studio/settings?tab=accounts&platform=youtube">{youtubeChannelName(a)} 다시 연결</a>)}
    {target!=="tiktok"&&eligible.some(a=>String(a.id)===account)&&<><div className="mg-form">{target==="youtube"&&<>
      <label>공개 범위<select value={privacy} onChange={e=>setPrivacy(e.target.value)}><option value="private">비공개</option><option value="unlisted">일부 공개</option><option value="public">공개</option></select></label>
      <label>아동용 영상인가요?<select value={audience} onChange={e=>setAudience(e.target.value)}><option value="">선택</option><option value="no">아니요</option><option value="yes">예</option></select></label></>}
      <label>예약 시각 (한국 시간)<input type="datetime-local" value={due} onChange={e=>setDue(e.target.value)}/></label></div>
      {due&&<small>예약 시각에 NewsFlow가 실행 중이어야 합니다.</small>}
      <label><input type="checkbox" checked={approved===fingerprint} onChange={e=>setApproved(e.target.checked?fingerprint:"")}/>선택한 계정·영상·문구와 사용 권리를 확인했습니다.</label>
      <button className="primary" disabled={busy||!sha||approved!==fingerprint||(target==="youtube"&&!audience)} onClick={()=>void submit()}>{busy?"처리 중…":due?"예약 게시 확정":"바로 게시"}</button></>}
    {jobs.map(j=><div className="mg-actions" key={j.id}><span>{destinations[j.platform]} · {j.message}{j.due&&" · "+new Date(j.due).toLocaleString("ko-KR",{timeZone:"Asia/Seoul"})}</span>
      {j.url&&<a href={j.url} target="_blank" rel="noreferrer">게시물 보기</a>}
      {j.status==="queued"&&<button disabled={busy} onClick={()=>void submit(j.id)}>취소</button>}</div>)}
    {error&&<p role="alert">{error}</p>}
  </Panel>;
}

