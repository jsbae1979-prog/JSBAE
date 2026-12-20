import {useEffect, useRef, useState} from "react";

type Account = {id:number;label:string;ready:boolean;status:string;message:string};
type Job = {id:number;state:string;message:string;account:number;url?:string;checkable:boolean};
type Connection = {configured:boolean;accounts:Account[];pending:boolean;redirect:string;jobs:Job[]};
type Creator = {name:string;choices:string[];disabled:Record<string,boolean>;maximum:number;duration:number;sha:string};

export default function TikTokDirect({project,caption,csrf}:{project:string;caption:string;csrf:string}) {
  const [data,setData]=useState<Connection|null>(null), [account,setAccount]=useState(0);
  const [creator,setCreator]=useState<Creator|null>(null), [busy,setBusy]=useState(false);
  const [error,setError]=useState(""), [notice,setNotice]=useState("");
  const [key,setKey]=useState(""), [secret,setSecret]=useState("");
  const [privacy,setPrivacy]=useState(""), [options,setOptions]=useState<Record<string,boolean>>({});
  const [approved,setApproved]=useState(""), [refresh,setRefresh]=useState(0);
  const lock=useRef(false);
  const choices:Record<string,string>={SELF_ONLY:"나만 보기",PUBLIC_TO_EVERYONE:"전체 공개",
    MUTUAL_FOLLOW_FRIENDS:"맞팔로우 친구",FOLLOWER_OF_CREATOR:"팔로워"};
  const signature=JSON.stringify([project,account,creator?.sha,caption,privacy,options]);
  async function api(path:string, values?:Record<string,string>) {
    const response=await fetch("/api/studio/tiktok/"+path,values?{method:"POST",
      body:new URLSearchParams({...values,csrf_token:csrf})}:{cache:"no-store"});
    const result=await response.json();
    if(!response.ok)throw Error(typeof result.detail==="string"?result.detail:"TikTok 요청을 확인하세요.");
    return result;
  }
  useEffect(()=>{
    let active=true, timer:ReturnType<typeof setTimeout>;
    async function load(){
      try {
        const info:Connection=await api("status?project="+encodeURIComponent(project));
        if(!active)return;
        setData(info);
        const usable=info.accounts.filter(a=>a.ready||a.status==="expired");
        setAccount(old=>usable.some(a=>a.id===old)?old:(usable.length===1?usable[0].id:0));
        if(info.pending)timer=setTimeout(load,2500);
      }catch(e){if(active)setError((e as Error).message);}
    }
    void load();return ()=>{active=false;clearTimeout(timer);};
  },[project,refresh]);
  useEffect(()=>{
    let active=true;
    setCreator(null);setPrivacy("");setOptions({});setApproved("");
    if(account&&project)api("creator",{account:String(account),project}).then(c=>{if(active)setCreator(c);})
      .catch(e=>{if(active)setError(e.message);});
    return ()=>{active=false;};
  },[account,project,refresh]);
  const waitingJob=data?.jobs.find(j=>j.state==="processing"&&j.checkable);
  useEffect(()=>{
    if(!waitingJob)return;
    let active=true, timer:ReturnType<typeof setTimeout>;
    async function poll(){
      try{
        const job:Job=await api("check",{project,job:String(waitingJob!.id)});
        if(!active)return;
        setData(old=>old&&({...old,jobs:old.jobs.map(j=>j.id===job.id?job:j)}));
        if(job.state==="processing")timer=setTimeout(poll,10000);
      }catch{if(active)setNotice("TikTok 처리 상태를 다시 확인해 주세요.");}
    }
    timer=setTimeout(poll,10000);
    return ()=>{active=false;clearTimeout(timer);};
  },[project,waitingJob?.id]);
  async function act(path:string,values:Record<string,string>){
    if(lock.current)return;
    lock.current=true;setBusy(true);setError("");setNotice("");
    try{
      const result=await api(path,values);
      if(path==="client"){setSecret("");setKey("");setNotice("TikTok 앱 설정을 저장했습니다.");}
      else if(path==="connect")setNotice("TikTok 로그인 창에서 계정을 선택해 주세요.");
      else setNotice(result.message||"상태를 확인했습니다.");
      setRefresh(n=>n+1);
    }catch(e){setError((e as Error).message);}
    finally{lock.current=false;setBusy(false);}
  }
  const flag=(name:string,label:string,disabled=false)=><label key={name}>
    <input type="checkbox" checked={!!options[name]} disabled={disabled||busy}
      onChange={e=>setOptions(old=>({...old,[name]:e.target.checked}))}/>{label}</label>;
  const readyAccounts=data?.accounts.filter(a=>a.ready||a.status==="expired")??[];
  return <section className="mg-panel" aria-label={project?"TikTok 바로 게시":"TikTok 계정 설정"}><h3>{project?"TikTok 바로 게시":"TikTok 계정 설정"}</h3>
    {error&&<p role="alert">{error} <button type="button" onClick={()=>{setError("");setRefresh(n=>n+1);}}>다시 확인</button></p>}
    {notice&&<p role="status">{notice}</p>}
    {!data&&!error&&<p>계정 확인 중…</p>}
    {data&&<>
      <details open={!data.configured||undefined}><summary>TikTok 앱 설정{data.configured?" · 저장됨":""}</summary>
        <p><a href="https://developers.tiktok.com/apps/" target="_blank" rel="noreferrer">TikTok 개발자 앱</a>에서 Desktop Login Kit와 Direct Post를 설정하세요.</p>
        <p>Redirect URI <code>{data.redirect}</code></p>
        <label>Client key<input value={key} autoComplete="off" onChange={e=>setKey(e.target.value)}/></label>
        <label>Client secret<input type="password" value={secret} autoComplete="new-password" onChange={e=>setSecret(e.target.value)}/></label>
        <button disabled={busy||!key.trim()||!secret.trim()||data.pending} onClick={()=>void act("client",{client_key:key,client_secret:secret})}>앱 설정 저장</button>
      </details>
      {data.configured&&<><button disabled={busy||data.pending} onClick={()=>void act("connect",{consent:"true"})}>
        {data.pending?"TikTok 로그인 대기 중":"TikTok 계정 연결"}</button>
        {data.accounts.filter(a=>!a.ready&&!["authorizing","exchanging","expired"].includes(a.status)).map(a=><div key={a.id}>
          {a.label} · {a.message} <button disabled={busy||data.pending} onClick={()=>void act("connect",{consent:"true",account:String(a.id)})}>다시 연결</button></div>)}</>}
      {!project&&readyAccounts.map(a=><p key={a.id}>{a.label} · {a.ready?"연결됨":"인증 갱신 필요"}</p>)}
      {readyAccounts.length>1&&<label>게시 계정<select value={account} onChange={e=>setAccount(Number(e.target.value))}>
        <option value="0">계정 선택</option>{readyAccounts.map(a=><option key={a.id} value={a.id}>{a.label}</option>)}</select></label>}
    </>}
    {creator&&<fieldset disabled={busy}><legend>{creator.name}</legend>
      <label>공개 범위<select value={privacy} onChange={e=>setPrivacy(e.target.value)}>
        <option value="">선택하세요</option>{creator.choices.map(p=><option key={p} value={p}>{choices[p]??p}</option>)}</select></label>
      {creator.duration>creator.maximum&&<p role="alert">이 계정은 최대 {creator.maximum}초까지 게시할 수 있습니다.</p>}
      <details><summary>상호작용 및 콘텐츠 표시</summary>
        {Object.entries({comment:"댓글 허용",duet:"듀엣 허용",stitch:"이어찍기 허용"}).map(([k,v])=>flag("allow_"+k,v,creator.disabled[k]))}
        {flag("ai","AI 생성 콘텐츠")}{flag("own_brand","내 브랜드 홍보")}{flag("branded","유료 파트너십")}
      </details>
      {options.branded&&<p><a href="https://www.tiktok.com/legal/page/global/bc-policy/en" target="_blank" rel="noreferrer">브랜드 콘텐츠 정책</a>이 적용됩니다. 나만 보기는 선택할 수 없습니다.</p>}
      <a href="https://www.tiktok.com/legal/page/global/music-usage-confirmation/en" target="_blank" rel="noreferrer">TikTok 음악 이용 조건</a>
      <label><input type="checkbox" checked={approved===signature} onChange={e=>setApproved(e.target.checked?signature:"")}/>
        음악 이용 조건{options.branded?"과 브랜드 콘텐츠 정책":""}에 동의하며 이 계정에 게시합니다.</label>
      <button className="primary" disabled={!privacy||!caption.trim()||caption.length>2200||approved!==signature||
        creator.duration>creator.maximum||(options.branded&&privacy==="SELF_ONLY")} onClick={()=>{
        const {ai,...rest}=options;
        void act("post",{project,account:String(account),sha:creator.sha,caption,ai:String(!!ai),consent:"true",
          options:JSON.stringify({...rest,privacy,music_consent:true,brand_consent:!!options.branded})});
      }}>바로 게시</button>
      {caption.length>2200&&<p>게시 문구를 2,200자 이내로 줄여 주세요.</p>}
    </fieldset>}
    {data?.jobs.map(j=><div key={j.id} role="status">{j.message}
      {j.checkable&&<button disabled={busy} onClick={()=>void act("check",{project,job:String(j.id)})}>게시 상태 확인</button>}
      {j.url&&<a href={j.url} target="_blank" rel="noreferrer">TikTok에서 보기</a>}</div>)}
  </section>;
}
