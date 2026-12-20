import {useEffect,useState,type ReactNode} from 'react';
import type {Item} from '../contracts';
import ImageResultPreview from './ImageResultPreview';
import {Panel} from './shared';
import type {Controller} from './shared';

export default function CompleteFeedEditor({batch,rank,f,onSelect,statusPanel}:{batch:Item;rank:number;f:any;onSelect:(n:number)=>void;csrf:string;statusPanel?:ReactNode;c:Controller}){
 const item=batch.items.find((x:Item)=>x.rank===rank);
 const [large,setLarge]=useState(false),[version,setVersion]=useState('');
 const [loaded,setLoaded]=useState(''),[failed,setFailed]=useState('');
 useEffect(()=>{setVersion('');},[batch.id,rank]);
 if(!item)return null;
 const old=item.history?.slice().reverse().find((x:Item)=>x.status==='success'&&x.filename);
 const history=(item.history??[]).filter((x:Item)=>x.status==='success'&&x.filename&&x.attempt!==item.attempt).slice().reverse();
 const selectedVersion=version?history.find((x:Item)=>String(x.attempt)===version):item;
 const image=selectedVersion?.status==='success'&&(version||item.mediaUrl) ? `/api/feed-batches/${batch.id}/items/${rank}/file?attempt=${selectedVersion.attempt}${selectedVersion.sha256?'&v='+encodeURIComponent(selectedVersion.sha256):''}` : '';
 const versionLabel=version?`이전 버전 ${version}`:`최신 버전 ${item.attempt}`;
 const download=image ? image+(image.includes('?')?'&':'?')+'download=true' : '';

 return <div className="complete-feed-column">{statusPanel}<Panel title={`TOP ${rank} · 완성 피드`}>
  <div className="photo-feed-thumbs">{batch.items.map((x:Item)=><button key={x.rank} aria-pressed={rank===x.rank} disabled={f.busy} onClick={()=>onSelect(x.rank)}>TOP {x.rank}{x.mediaUrl&&<img src={`/api/feed-batches/${batch.id}/items/${x.rank}/file?attempt=${x.attempt}${x.sha256?'&v='+encodeURIComponent(x.sha256):''}`} alt="" style={{height:80,objectFit:'contain'}}/>}</button>)}</div>
  {history.length>0&&<label>저장된 버전<select aria-label="저장된 버전" value={version} onChange={e=>setVersion(e.target.value)}><option value="">최신 버전 {item.attempt}</option>{history.map((x:Item)=><option key={x.attempt} value={String(x.attempt)}>이전 버전 {x.attempt}</option>)}</select></label>}
  {image?<div className="complete-feed-preview">
   {loaded!==image&&failed!==image&&<p role="status">{versionLabel} 불러오는 중…</p>}
   {failed===image&&<p role="alert">선택한 이미지를 불러오지 못했습니다. 다른 버전을 선택하거나 화면을 새로고침해 주세요.</p>}
   <button disabled={loaded!==image||failed===image} onClick={()=>setLarge(true)} style={{width:'100%',padding:0}} aria-label="완성 피드 크게 보기">
    <img key={image} src={image} onLoad={()=>{setLoaded(image);setFailed('');}} onError={()=>setFailed(image)} alt={`${item.content.title} · ${versionLabel}`} style={{display:'block',width:'100%',maxHeight:'75vh',objectFit:'contain',visibility:loaded===image&&failed!==image?'visible':'hidden'}}/>
   </button>
  </div>:<p>{old?'수정본 대기 · 이전 원본은 보존돼 있습니다.':'이미지 생성 대기'}</p>}

  {image&&<a href={download} download>이미지 저장</a>}
  {large&&image&&<ImageResultPreview name="완성 피드 확대" item={{title:`${item.content.title} · ${versionLabel}`,mediaUrl:image}} onClose={()=>setLarge(false)}/>}

 </Panel></div>;
}
