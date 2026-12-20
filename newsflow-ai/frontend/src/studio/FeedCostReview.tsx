import type {Item} from './contracts';

export default function FeedCostReview({batch,busy,onSave,onRefresh,expanded=false}:{batch:Item;busy:boolean;expanded?:boolean;onSave:(data:Item)=>void;onRefresh:()=>void}) {
  const cost=batch.costReview;
  if(batch.simulation||!cost)return null;
  const readiness=cost.readiness;
  return <details className="core-feed-cost" open={expanded || undefined}><summary>이미지 생성 비용</summary>
    {!cost.ready&&<p role="status">{cost.message}</p>}
    <details><summary>계산 근거·연결 상태</summary>
    {cost.ready&&<p>{cost.message}</p>}
    {readiness&&<div className="core-muted">
      <p>OpenAI 키: {readiness.keyConfigured?'등록됨':'미등록'} · 선택 모델: {readiness.modelVerified?'조회 확인됨':'미확인'}</p>
      {readiness.rateReference&&<p>공개 단가: 텍스트 입력 100만 토큰 US${readiness.rateReference.textInputPerMillionUsd} · 이미지 출력 100만 토큰 US${readiness.rateReference.imageOutputPerMillionUsd}. 총액 견적과 다릅니다. <a href={readiness.rateReference.source} target="_blank" rel="noreferrer">공식 단가</a></p>}
    </div>}
    </details>
    {cost.ready&&<>
      <p>이번 생성 예상 비용: US${cost.estimatedUsd ?? '미확정'}</p>
      <small>예상 비용이며 실제 청구액은 다를 수 있습니다.</small>
    </>}
    <div className="core-actions">
      <button disabled={busy} onClick={onRefresh}>비용 상태 새로고침</button>
      {!cost.ready&&<button disabled={busy||batch.canRecover||(readiness?.budgetAvailable===false || (readiness?.budgetAvailable===undefined && readiness?.costBoundVerified===false))} onClick={()=>onSave({limit:'prepare_estimate'})}>예상 비용 확인</button>}
    </div>
    {cost.basis==='app_budget_estimate'&&<p>응답 사용량 기준 US${cost.usageCalculatedUsd} · {cost.usageUnknown?'미확인 요청 있음':'실제 청구액 별도'}</p>}
    {cost.approvalSource === 'explicit_estimate' && cost.approved && <p>예상 비용 승인됨</p>}
  </details>;
}
