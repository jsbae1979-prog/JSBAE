import { useEffect, useRef, useState } from 'react';
import type { Item } from '../contracts';

type Props={project:Item; form:Item; setForm:(fn:(old:Item)=>Item)=>void; csrf:string; targets?:string[]};
export default function PostingCopyReview({project,form,setForm,csrf,targets=[]}:Props){
  const [state,setState]=useState<Item|null>(null),[provider,setProvider]=useState('claude_api');
  const [message,setMessage]=useState(''),[busy,setBusy]=useState(false),[confirm,setConfirm]=useState(false);
  const [suggestion,setSuggestion]=useState<Item|null>(null);
  const [reload,setReload]=useState(0),[loadError,setLoadError]=useState('');
  const lock=useRef(false),alive=useRef(true),dialog=useRef<HTMLDialogElement>(null);
  const activeProject=useRef(project.id); activeProject.current=project.id;
  const fields=()=>({title:form.title??project.title??'',description:form.description??'',hashtags:String(form.hashtags??'').split(/\s+/).filter(Boolean)});
  const fingerprint=JSON.stringify(fields());
  const target = targets[0] || (project.kind==='image'?'instagram':'youtube');
  const platform = ['youtube','instagram'].includes(target) ? target : '';
  const currentFingerprint=useRef(fingerprint);currentFingerprint.current=fingerprint;
  useEffect(()=>{const loadingFingerprint=currentFingerprint.current;let cancelled=false;alive.current=true;setState(null);setMessage('');setLoadError('');fetch('/api/studio/publishing/copy?project_id='+encodeURIComponent(project.id),{credentials:'same-origin',cache:'no-store'})
    .then(async r=>{const d=await r.json();if(!r.ok)throw Error(typeof d.detail==='string'?d.detail:'게시 문구를 읽지 못했습니다.');return d;})
    .then(d=>{if(cancelled)return;setState(d);setProvider(old=>d.providers.find((p:Item)=>p.id===old)?.ready?old:(d.providers.find((p:Item)=>p.ready)?.id??old));if(d.copy && currentFingerprint.current===loadingFingerprint)setForm(old=>{
      if (old.draft_id && !d.revision) return old;
      return {...old,...d.copy,hashtags:d.copy.hashtags.join(' ')};
    });})
    .catch(e=>{if(!cancelled)setLoadError(e instanceof Error?e.message:'게시 문구를 불러오지 못했습니다.');});
    return()=>{cancelled=true;alive.current=false};},[project.id,reload]);
  useEffect(()=>{if(confirm)dialog.current?.showModal();else dialog.current?.close();},[confirm]);
  async function post(action:string,extra:Item){
    if(!state)throw Error('콘텐츠를 다시 선택하세요.');
    const body=new URLSearchParams({csrf_token:csrf,project_id:project.id,source_hash:state.sourceHash,revision:String(state.revision),...extra});
    const r=await fetch('/api/studio/publishing/copy/'+action,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/x-www-form-urlencoded'},body});
    const d=await r.json().catch(()=>null);
    if(!r.ok)throw Error(typeof d?.detail==='string'?d.detail:'요청을 완료하지 못했습니다. 자동으로 다시 요청하지 않습니다.');return d;
  }
  async function run(action:'save'|'review'|'apply'|'validate'|'prepare'){
    if(lock.current||!state)return;lock.current=true;setBusy(true);setMessage('');setConfirm(false);
    const before=fingerprint, requestedProject=project.id;
    try{
      const result=await post(action,action==='prepare'?{copy:before,preparation:JSON.stringify({
        platforms:targets,content_reviewed:true,rights_reviewed:true,sources_reviewed:true
      })}:action==='review'?{provider,platform,consent:'true',request_id:crypto.randomUUID().replaceAll('-',''),copy:before}:action==='apply'?{review_id:String(suggestion?.id)}:{copy:before});
      if(!alive.current||activeProject.current!==requestedProject)return;
      if(action==='validate'){setMessage('제목·설명·해시태그 형식을 확인했습니다. 게시 승인과는 별도입니다.');}
      else if(action==='review'){setSuggestion({...result,formFingerprint:before});setMessage('수정안을 확인한 뒤 적용해 주세요.');}
      else{setState(old=>({...old,...result,preparationCurrent:result.sourceHash===old?.sourceHash}));
        if(currentFingerprint.current===before){setForm(old=>({...old,...result.copy,hashtags:result.copy.hashtags.join(' ')}));setMessage(action==='prepare'?'게시 준비를 저장했습니다.':'게시 문구를 저장했습니다.');}
        else setMessage('요청한 문구를 저장했습니다. 이후 입력한 변경 내용은 아직 저장하지 않았습니다.');
        setSuggestion(null);}
    }catch(e){if(alive.current&&activeProject.current===requestedProject)setMessage(e instanceof Error?e.message:'저장 실패');}
    finally{lock.current=false;if(alive.current)setBusy(false);}
  }
  const selected=state?.providers.find((x:Item)=>x.id===provider);
  return <section className="mg-copy-review" aria-label="게시 문구 검토">
    <div className="mg-actions">
      <button disabled={busy||!state} onClick={()=>void run('save')}>저장</button>
      <button type="button" disabled={busy} onClick={()=>{setMessage('');setConfirm(true)}}>AI 문구 다듬기</button>
    </div>
    {['image_video','character'].includes(project.kind) && <>
      {targets.length > 0 && <button disabled={busy||!state} onClick={()=>void run('prepare')}>
        콘텐츠·권리·출처 확인 후 게시 준비 저장
      </button>}
      {state?.preparationCurrent && state.preparation && <small>저장된 게시 준비 · {state.preparation.platforms.join(', ')}</small>}
    </>}
    {(targets.includes('instagram')||project.kind==='image')&&<p className="mg-muted">인스타는 해시태그 3~5개 권장</p>}
    {!!state?.claimWarnings?.length&&<div role="note" className="mg-claim-warning" style={{color:"#ffe3a0",background:"#3a3020",border:"1px solid #8a6d31",borderRadius:8,padding:"10px 12px"}}>
      <strong>원문 근거 확인</strong>
      <ul>{state.claimWarnings.map((warning:string,i:number)=><li key={i}>{warning.split(' 근거를 검토하고')[0]}</li>)}</ul>
      <small>수사 중인 사건은 단정하지 말고 ‘수사 중’으로 표현하세요.</small>
    </div>}
    {busy&&<p role="status">{suggestion?'게시 문구 처리 중…':'요청 처리 중…'}</p>}
    {message&&<p role="status">{message}</p>}
    {suggestion&&<div className="mg-copy-suggestion"><strong>AI 수정안</strong>
      <dl><dt>제목</dt><dd>{suggestion.suggestion.title}</dd><dt>설명</dt><dd className="mg-copy-description">{suggestion.suggestion.description}</dd><dt>해시태그</dt><dd>{suggestion.suggestion.hashtags.join(' ')}</dd></dl>
      {suggestion.suggestion.notes.map((s:string,i:number)=><p key={i} className="mg-muted">{s}</p>)}
      <button disabled={busy||fingerprint!==suggestion.formFingerprint} onClick={()=>void run('apply')}>수정안 적용·저장</button>
      <button disabled={busy} onClick={()=>setSuggestion(null)}>현재 문구 유지</button>
      {fingerprint!==suggestion.formFingerprint&&<p>입력 내용이 변경되었습니다. 기존 제안은 적용하지 않습니다.</p>}
    </div>}
    <dialog ref={dialog} aria-label="AI 게시 문구 검토" className="mg-copy-dialog" onCancel={()=>setConfirm(false)}>
      <h2>제목·설명·해시태그 다듬기</h2>
      {!state && (loadError ? <div role="alert">{loadError} <button onClick={()=>setReload(x=>x+1)}>다시 불러오기</button></div> : <p role="status">선택한 콘텐츠의 문구와 AI 연결을 확인하고 있습니다.</p>)}
      {state && <>
      <label>검토 AI<select aria-label="게시 문구 검토 AI" value={provider} onChange={e=>setProvider(e.target.value)}>
        {(state?.providers??[]).map((p:Item)=><option key={p.id} value={p.id}>{p.id==='claude_api'?'Claude':'OpenAI'} · {p.model}</option>)}
      </select></label>
      <p>이번 요청 상한 US${selected?.limitUsd??'미설정'}. 저장된 주제·대본과 입력한 문구만 전송합니다.</p>
      {platform && <p>{platform==='youtube'?'YouTube 인기 영상의 해시태그를 조회합니다.':'Instagram 인기 게시물에서 관련 태그가 부족하면 YouTube 인기 영상도 참고합니다.'}</p>}
      <p className="mg-muted">영상·이미지 파일은 전송하지 않습니다. 수정안 확인 후 적용하며 실제 게시는 하지 않습니다.</p>
      {!selected?.ready&&<p role="status">{selected?.reasons?.join(' · ') || '모델 연결을 확인하세요.'} <a href="/studio/settings">설정 열기</a></p>}
      </>}
      <div className="mg-actions"><button onClick={()=>setConfirm(false)}>취소</button><button disabled={busy||!selected?.ready} onClick={()=>void run('review')}>검토 요청 · 유료</button></div>
    </dialog>
  </section>
}
