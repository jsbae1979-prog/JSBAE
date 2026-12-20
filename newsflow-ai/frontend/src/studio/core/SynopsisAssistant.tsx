import {useRef, useState, type ReactNode} from "react";
import {genres, resolveStory, type Genre, type Suggestion} from "./storyPreferences";

export type StoryBrief = {studio:"image"|"character"; idea:string; topic?:string; task?:"topic"; image_topic?:string; genre?:Genre; secondary_genre?:Genre|null;
  seconds?:number|null; style?:string; dialogue?:boolean; cast?:string[]; new_character?:string};

type Props = {priceLimit?:string|null; csrf:string; brief:StoryBrief; disabled:boolean; onApply:(text:string,choice?:Suggestion,fresh?:boolean)=>void;
  fieldId?:string; children?:ReactNode;
  pending:boolean; onPending:(value:boolean)=>void};

export default function SynopsisAssistant({priceLimit,csrf, brief, disabled, onApply, pending, onPending,fieldId,children}:Props) {
  const topic=brief.task==="topic";
  const label=topic?"주제":"줄거리";
  const action=topic?"AI 주제 추천":"AI 줄거리 생성";
  const [open,setOpen]=useState(false);
  const [result,setResult]=useState("");
  const [compare,setCompare]=useState(false);
  const [pair,setPair]=useState<(Suggestion & {strength:string})[]>([]);
  const [best,setBest]=useState(0);
  const [choice,setChoice]=useState<Suggestion>();
  const [error,setError]=useState("");
  const [review,setReview]=useState("");
  const [mode,setMode]=useState<"fresh"|"guided">("fresh");
  const [notice,setNotice]=useState("");
  const fresh=topic&&mode==="fresh";
  const canGuide=!!(brief.topic?.trim()||brief.idea.trim());
  const submitted=useRef("");
  const requestId=useRef("");
  const lock=useRef(false);
  const input=JSON.stringify(topic?{...brief,topic_mode:mode,...(fresh?{topic:undefined,idea:undefined}:{})}:compare?{...brief,compare:true}:brief);
  const changed=!!submitted.current && submitted.current!==input;
  function close(){
    setPair([]);setOpen(false);setResult("");setChoice(undefined);setReview("");setError("");setNotice("");setMode("fresh");submitted.current="";
  }
  async function generate(){
    if(lock.current || pending || disabled || !csrf || changed || (topic&&!fresh&&!canGuide))return;
    lock.current=true;onPending(true);setError("");
    try{
      if(!review)requestId.current=crypto.randomUUID().replaceAll("-","");
      submitted.current=input;
      const response=await fetch("/api/studio/synopsis",{method:"POST",credentials:"same-origin",
        headers:{Accept:"application/json"},body:new URLSearchParams({csrf_token:csrf,brief:input,
          request_id:requestId.current,consent:"true",review_token:review})});
      const data=await response.json();
      if(response.status===409 && typeof data.review_token==="string")setReview(data.review_token);
      else setReview("");
      const value=topic?data.topic:data.synopsis;
      if(response.ok && compare && data.candidates?.length===2){
        const i=data.recommended===2?1:0;
        setBest(i);setPair(data.candidates);setChoice(data.candidates[i]);setResult(data.candidates[i].synopsis);
      }else if(response.ok && typeof value==="string" && value.trim()){
        setResult(value.trim());
        setNotice(data.notice||"");
        if(!topic && brief.studio==="character")setChoice(data);
      }
      else setError(typeof data.detail==="string"?data.detail:label+" 생성 결과를 확인할 수 없습니다. Claude 사용 기록을 확인하세요.");
    }catch{
      setReview("");setError("응답을 확인하지 못했습니다. Claude 사용 기록을 확인하세요. 자동 재요청하지 않습니다.");
    }finally{lock.current=false;onPending(false);}
  }
  const preview=choice && resolveStory(choice,brief.genre??"auto",brief.secondary_genre??"",
    brief.dialogue===undefined?"auto":brief.dialogue?"on":"off");
  const button=<button type="button" style={{justifySelf:"start",...(fieldId?{fontSize:12,padding:"5px 10px",color:"#aee9ff"}:{})}}
    disabled={disabled||!csrf||pending||open} aria-expanded={open}
    onClick={()=>setOpen(true)}>{action} · Claude</button>;
  const panel=open && <div role="group" aria-label={action} aria-busy={pending&&lock.current}
    style={{display:"grid",gap:8,border:"1px solid #35547b",borderRadius:10,padding:12,
      background:"#0b1d33",lineHeight:1.55,overflowWrap:"anywhere",color:"#dceaff",fontSize:13}}>
    {pending&&lock.current?<span role="status">{topic?"Claude가 주제를 고르고 있습니다…":"Claude가 줄거리를 쓰고 있습니다…"}</span>:<>
      {topic&&!result&&!review&&!error&&<div role="group" aria-label="주제 추천 방식" style={{display:"flex",gap:6,flexWrap:"wrap"}}>
        {(["fresh","guided"] as const).map(item=><button type="button" key={item}
          aria-pressed={mode===item} disabled={item==="guided"&&!canGuide}
          style={{fontSize:13,padding:"6px 12px",...(mode===item?{background:"#204970",borderColor:"#5fe1fa",color:"#fff"}:{})}}
          onClick={()=>setMode(item)}>{item==="fresh"?"새 주제 추천":"입력 내용 활용"}</button>)}
      </div>}
      {!topic&&brief.studio==="character"&&!result&&!review&&!error&&
        <label className="cw-check"><input type="checkbox" checked={compare} onChange={e=>setCompare(e.target.checked)}/>
        두 가지 줄거리 비교 · 한 번에 요청</label>}
      {!result&&!error&&priceLimit&&<small>Claude 1회 최대 US${priceLimit}</small>}
      {pair.map((item,i)=><button key={i} type="button" aria-pressed={choice===item} className="cw-idea"
          onClick={()=>{setChoice(item);setResult(item.synopsis);}}>
          <strong>{i+1}안 {i===best?"· 추천":""} · {item.strength}</strong>{item.synopsis}</button>)}
      {changed && <small>{result?"요청 이후 입력이 바뀌었습니다. 적용하면 현재 "+label+"가 교체됩니다.":"입력이 바뀌었습니다. 닫고 다시 선택하세요."}</small>}
      {preview && <strong>{genres[preview.genre]}{preview.secondary_genre?" · "+genres[preview.secondary_genre]:""} · 대사 {preview.dialogue?"ON":"OFF"}</strong>}
      {result?pair.length?null:<span role="status">{result}</span>:error?<span role="alert">{error}</span>:
        <span>{brief.studio==="image"?"이미지 주제와 입력한 글로 15초 이야기를 만듭니다. 사진은 보내지 않습니다.":
          fresh?"입력한 주제·줄거리는 제외합니다. 최근 추천 최대 30개를 Claude에 보내 후보 3개 중 덜 겹치는 하나를 고릅니다.":
          topic?(brief.idea.trim()?"현재 줄거리에서 핵심 주제를 뽑습니다.":"입력한 주제의 단서를 살려 새롭게 제안합니다."):
          brief.topic?.trim()?(brief.idea.trim()?"주제에 맞게 현재 줄거리를 다듬습니다.":"주제를 분석해 인물의 행동과 결말이 이어지는 줄거리를 만듭니다."):
          brief.idea.trim()?"입력한 아이디어와 제작 설정에 맞춰 이야기를 확장합니다.":"줄거리를 비워 두면 선택한 제작 설정으로 새 이야기를 만듭니다."}
          {" "}{fresh?"API 비용이 발생합니다.":"Claude에 텍스트를 보내며 API 비용이 발생합니다."}</span>}
      {topic&&!fresh&&!result&&!error&&<small>추천한 주제는 이후 새 추천에서 중복을 피하는 데 사용됩니다.</small>}
      {notice&&<small role="alert">{notice}</small>}
      <div style={{display:"flex",flexWrap:"wrap",gap:8}}>
        {result?<button type="button" disabled={disabled||pending} onClick={()=>{onApply(result,choice,fresh);close();}}>
          {fresh&&brief.idea.trim()?"새 주제 적용 · 줄거리 비우기":label+"에 적용"}</button>:
          !changed && (!error||review) && <button type="button" disabled={disabled||pending||!csrf||(topic&&!fresh&&!canGuide)} onClick={()=>void generate()}>
            {review?"이전 요청 유지 · 새 "+label+"만 생성":"유료 생성 1회"}</button>}
        <button type="button" onClick={close}>닫기</button>
      </div>
    </>}
  </div>;
  if(!fieldId)return panel||button;
  return <div style={{display:"grid",gap:7,minWidth:0}}>
    <div style={{display:"flex",alignItems:"center",justifyContent:"space-between",flexWrap:"wrap",gap:6}}>
      <label htmlFor={fieldId}>{label}</label>{button}
    </div>
    {children}{panel}
  </div>;
}
