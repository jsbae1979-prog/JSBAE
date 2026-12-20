import { useEffect, useState } from "react";
import { CalendarPlus, Search, Clock3 } from "lucide-react";
import { label, safeMedia, type Item } from "../contracts";
import { Panel, Empty, Badge, Action, PlatformIcon, date, type Controller } from "./shared";
export default function Automation({
  c,
}: {
  c: Controller;
  onNavigate: (p: string) => void;
}) {
  const [id, setId] = useState(""),
    [query, setQuery] = useState(""),
    [creating, setCreating] = useState<'' | 'news-images' | 'news-shorts' | 'character-shorts' | 'trend-shorts'>(() =>
      { const kind = new URLSearchParams(location.search).get('create'); return kind === 'trend-shorts' || kind === 'character-shorts' ? kind : ''; }),
    [trendTopic, setTrendTopic] = useState(''),
    [characterId, setCharacterId] = useState('auto'),
    [characterScheduleKind, setCharacterScheduleKind] = useState<'once' | 'daily'>('once'),
    [onceDate, setOnceDate] = useState(() => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`; }),
    [time, setTime] = useState("09:00"),
    [targets, setTargets] = useState<string[]>(['instagram']),
    [saving, setSaving] = useState(false),
    [createError, setCreateError] = useState(""),
    [liveRuns, setLiveRuns] = useState<Item[] | null>(null);
  const rows = c.list("schedules").filter(row => ["active", "paused"].includes(row.status)),
    selected = rows.find((x) => String(x.id) === id) ?? rows[0],
    runs = liveRuns ?? c.list("runs");
  const hasRunning = runs.some(x => ['running','dispatching'].includes(String(x.status)));
  useEffect(() => { setLiveRuns(null); }, [c.view]);
  useEffect(() => {
    if (!hasRunning) return;
    let active = true;
    const refresh = async () => {
      try {
        const response=await fetch('/api/studio/modules/automation',{credentials:'same-origin',cache:'no-store'});
        if (!response.ok) return;
        const data=await response.json();
        if (active && data?.module==='automation' && Array.isArray(data?.collections?.runs)) setLiveRuns(data.collections.runs);
      } catch { /* A read failure does not restart or alter the active job. */ }
    };
    const timer=window.setInterval(()=>void refresh(),10000);
    return ()=>{active=false;window.clearInterval(timer);};
  }, [hasRunning]);
  const runnerReady = c.view?.schedulerStatus?.running && !c.view.schedulerStatus.error;
  const filteredRows = rows.filter(row => row.name.toLowerCase().includes(query.toLowerCase()));
  async function saveImageSchedule() {
    if (saving || !c.view?.csrfToken) return;
    setSaving(true); setCreateError("");
    try {
      const body = new URLSearchParams({csrf_token:c.view.csrfToken, kind:'daily', local_time:time, consent:'true'});
      if (creating === 'trend-shorts') body.set('topic', trendTopic.trim());
      if (creating === 'character-shorts') {
        body.set('character_id', characterId === 'auto' ? '' : characterId); body.set('auto_character', String(characterId === 'auto')); body.set('kind', characterScheduleKind);
        if (characterScheduleKind === 'once') body.set('once_date', onceDate);
      }
      targets.forEach(target=>body.append('platforms',target));
      const response = await fetch(`/api/schedules/${creating}`, {method:'POST', credentials:'same-origin', body});
      const data = await response.json().catch(()=>({}));
      if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '예약을 저장하지 못했습니다.');
      setCreating(''); setId(String(data.id)); await c.load();
    } catch (e) { setCreateError(e instanceof Error ? e.message : '예약을 저장하지 못했습니다.'); }
    finally { setSaving(false); }
  }
  async function continueCharacter(runId: string) {
    if (saving || !c.view?.csrfToken) return;
    setSaving(true); setCreateError('');
    try {
      const body = new URLSearchParams({csrf_token:c.view.csrfToken});
      const response = await fetch(`/api/schedules/runs/${runId}/recover-character-script`, {method:'POST',credentials:'same-origin',body});
      const data = await response.json().catch(()=>({}));
      if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '저장된 대본을 확인하세요.');
      await c.load();
    } catch (e) { setCreateError(e instanceof Error ? e.message : '저장된 대본을 확인하세요.'); }
    finally { setSaving(false); }
  }
  async function hideRun(run: Item) {
    if (saving || !c.view?.csrfToken) return;
    setSaving(true); setCreateError('');
    try {
      const body=new URLSearchParams({csrf_token:c.view.csrfToken,revision:String(run.revision)});
      const response=await fetch(`/api/schedules/runs/${run.id}/hide-history`,{method:'POST',credentials:'same-origin',body});
      const data=await response.json().catch(()=>({}));
      if (!response.ok) throw Error(typeof data.detail==='string'?data.detail:'기록을 삭제하지 못했습니다.');
      setLiveRuns(current=>current?.filter(item=>item.id!==run.id) ?? null); await c.load();
    } catch(e) { setCreateError(e instanceof Error?e.message:'기록을 삭제하지 못했습니다.'); }
    finally { setSaving(false); }
  }
  async function approveRunCost(run: Item) {
    const approval = run.costApproval;
    if (saving || !c.view?.csrfToken || !approval?.stage || !approval?.quoteUsd) return;
    setSaving(true); setCreateError('');
    try {
      const body = new URLSearchParams({csrf_token:c.view.csrfToken, stage:String(approval.stage),
        quote_usd:String(approval.quoteUsd), consent:'true'});
      const response = await fetch(`/api/schedules/runs/${run.id}/approve-cost`,
        {method:'POST', credentials:'same-origin', body});
      const data = await response.json().catch(()=>({}));
      if (!response.ok) throw Error(typeof data.detail==='string' ? data.detail : '비용 승인을 저장하지 못했습니다.');
      setLiveRuns(null); await c.load();
    } catch(e) { setCreateError(e instanceof Error ? e.message : '비용 승인을 저장하지 못했습니다.'); }
    finally { setSaving(false); }
  }
  async function refreshSceneCost(run: Item) {
    if (saving || !c.view?.csrfToken) return;
    setSaving(true); setCreateError('');
    try {
      const body=new URLSearchParams({csrf_token:c.view.csrfToken});
      const response=await fetch(`/api/schedules/runs/${run.id}/refresh-scene-cost`,
        {method:'POST',credentials:'same-origin',body});
      const data=await response.json().catch(()=>({}));
      if (!response.ok) throw Error(typeof data.detail==='string' ? data.detail : '견적을 다시 확인하지 못했습니다.');
      setLiveRuns(null); await c.load();
    } catch(e) { setCreateError(e instanceof Error ? e.message : '견적을 다시 확인하지 못했습니다.'); }
    finally { setSaving(false); }
  }
  return (
    <>
      <div className="mg-shortcuts">
        <button type="button" onClick={()=>{setCreating(v=>v === 'news-images' ? '' : 'news-images');setCreateError('')}}>
          <CalendarPlus />뉴스 TOP 3 이미지 예약<span>매일 정한 시간에 제작</span>
        </button>
        <button type="button" onClick={()=>{setCreating(v=>v === 'news-shorts' ? '' : 'news-shorts');setCreateError('')}}>
          <CalendarPlus />AI 뉴스 쇼츠 예약<span>영상·내레이션·자막 자동 제작</span>
        </button>
        <button type="button" onClick={()=>{setCreating(v=>v === 'character-shorts' ? '' : 'character-shorts');setCreateError('')}}>
          <CalendarPlus />캐릭터 쇼츠 예약<span>대본부터 영상까지 자동 제작</span>
        </button>
        <button type="button" onClick={()=>{setCreating(v=>v === 'trend-shorts' ? '' : 'trend-shorts');setCreateError('')}}>
          <CalendarPlus />트렌드 쇼츠 예약<span>인기 영상 참고 · 새로운 이야기 제작</span>
        </button>
      </div>
      {creating && <Panel className="mg-create-schedule" title={creating === 'trend-shorts' ? '트렌드 쇼츠 예약' : creating === 'character-shorts' ? '캐릭터 쇼츠 예약' : creating === 'news-shorts' ? 'AI 뉴스 쇼츠 예약' : '뉴스 TOP 3 이미지 예약'}>
        <p className="mg-muted">{creating === 'news-images' ? '뉴스 수집 → TOP 3 분석 → 이미지 3장' : creating === 'news-shorts' ? '뉴스 수집 → TOP 3 분석 → 첫 기사 쇼츠' : creating === 'trend-shorts' ? '인기 영상 검색 → 새 이야기 → 쇼츠' : '캐릭터 → 이야기 → 쇼츠'} · 게시 초안으로 저장</p>
        <div className="mg-reservation-fields">
        {creating === 'trend-shorts' && <label>주제 <input value={trendTopic} maxLength={120} placeholder="예: 여행, 일상, 반려동물" onChange={e=>setTrendTopic(e.target.value)} /></label>}
        {creating === 'character-shorts' && <label>캐릭터 <select value={characterId} onChange={e=>setCharacterId(e.target.value)}>
          <option value="auto">AI 캐릭터 자동 완성</option>{(c.view?.catalog.characterProfiles ?? []).map((p: {id:string;name_ko:string})=><option key={p.id} value={p.id}>{p.name_ko}</option>)}
        </select></label>}
        {creating === 'character-shorts' && <label>실행 주기 <select value={characterScheduleKind} onChange={e=>setCharacterScheduleKind(e.target.value as 'once' | 'daily')}>
          <option value="once">한 번</option><option value="daily">매일</option>
        </select></label>}
        {creating === 'character-shorts' && characterScheduleKind === 'once' && <label>실행 날짜 <input type="date" value={onceDate} onChange={e=>setOnceDate(e.target.value)} /></label>}
        <label>{creating === 'character-shorts' && characterScheduleKind === 'once' ? '실행 시간' : '매일 실행 시간'} <input type="time" value={time} onChange={e=>setTime(e.target.value)} /></label>
        <fieldset className="mg-draft-targets"><legend>초안 플랫폼</legend><div>
          {[['instagram','Instagram'],['youtube','YouTube'],['tiktok','TikTok']].map(([value,name])=>
            <label key={value}><input type="checkbox" checked={targets.includes(value)} onChange={e=>setTargets(prev=>e.target.checked?[...prev,value]:prev.filter(x=>x!==value))}/><PlatformIcon id={value}/>{name}</label>)}
        </div></fieldset></div>
        <details><summary>API 사용 및 전송 안내</summary><p className="mg-muted">{creating === 'trend-shorts' ? '연결된 유튜브 계정으로 공개 정보를 검색하고 참고 제목을 AI 공급사에 전송합니다.' : creating === 'character-shorts' ? characterId === 'auto' ? 'OpenAI로 캐릭터 이미지를 만들고 영상 공급사에 전송합니다.' : '선택한 캐릭터 참조 이미지를 영상 공급사에 전송합니다. 사용하지 않은 저장 주제가 필요합니다.' : 'AI 공급사에 기사 내용을 전송합니다.'}</p>
        {creating === 'news-shorts' && <p className="mg-muted">영상 비용은 USD 작업 한도로 확인하며, ElevenLabs 음성에는 별도 크레딧이 사용됩니다.</p>}</details>
        <div className="mg-actions"><button disabled={saving || !time || !targets.length || (creating === 'trend-shorts' && !trendTopic.trim()) || (creating === 'character-shorts' && (!characterId || (characterScheduleKind === 'once' && !onceDate)))} onClick={()=>void saveImageSchedule()}>예약 시작 · API 사용</button>
          <button disabled={saving} onClick={()=>setCreating('')}>취소</button></div>
        {createError && <p role="alert">{createError}</p>}
      </Panel>}
      <div className={"mg-reservations" + (selected ? " has-detail" : "")}>
        <Panel
          title="제작 예약 목록"
          className="mg-schedules"
          tools={<div className="mg-reservation-status"><span role="status" title="앱과 PC가 켜져 있을 때 실행됩니다">{runnerReady ? '실행기 작동 중' : '실행기 확인 필요'}</span><span className="mg-badge">{rows.length}개</span></div>}
        >
          {!!rows.length && <><label className="mg-search">
            <Search size={16} />
            <input
              aria-label="예약 검색"
              placeholder="제목 또는 주제를 검색하세요"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </label>
          <div className="mg-table-scroll">
            <table>
              <thead>
                <tr>
                  <th>상태</th>
                  <th>제목 / 주제</th>
                  <th>제작 유형</th>
                  <th>주기 · 시간</th>
                  <th>다음 실행</th>
                  <th>게시 초안 대상</th>
                </tr>
              </thead>
              <tbody>
                {filteredRows                  .map((x) => (
                    <tr
                      key={x.id}
                      className={selected?.id === x.id ? "selected" : ""}
                    >
                      <td>
                        <Badge value={x.status} />
                      </td>
                      <td>
                        <button
                          className="mg-table-select"
                          aria-pressed={selected?.id === x.id}
                          onClick={() => setId(String(x.id))}
                        >
                          {x.name}
                        </button>
                      </td>
                      <td>{x.automationMode === 'trend_shorts' ? '트렌드 쇼츠' : x.automationMode === 'news_images' ? 'TOP 3 이미지' : x.automationMode === 'news_shorts' ? 'AI 뉴스 쇼츠' : x.automationMode === 'character_shorts' ? '캐릭터 쇼츠' : '기본 뉴스 제작'}</td>
                      <td>
                        {label(x.kind)}
                        <small>{x.local_time}</small>
                      </td>
                      <td>{x.status === "active" ? date(x.next_run_at) : "일시 정지"}</td>
                      <td>{(x.platforms ?? []).map((p: string) => ({youtube:"YouTube",instagram:"Instagram",tiktok:"TikTok",facebook:"Facebook"}[p] ?? p)).join(" · ") || "—"}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
          {!filteredRows.length && <p>검색 결과가 없습니다.</p>}</>}
          {!rows.length && <Empty>저장된 제작 예약이 없습니다.</Empty>}
          <details className="mg-legacy-schedule"><summary>기존 예약 방식</summary>
            <Action c={c} id="scheduler_save" context={{name:"뉴스 제작 예약",kind:"daily",local_time:"09:00",source:"feeds",duration:30,platform:"youtube",voice:"default"}}>기본 뉴스 예약 만들기</Action>
          </details>
        </Panel>
        {selected && <Panel
          title="예약 상세 설정"
          className="mg-schedule-detail"
          tools={
            <Action
              c={c}
              id="scheduler_save"
              context={
                selected ? { ...selected, schedule_id: selected.id } : {}
              }
              disabled={!selected || ['news_images', 'news_shorts', 'character_shorts', 'trend_shorts'].includes(String(selected.automationMode))}
              primary
            >
              편집 · 저장
            </Action>
          }
        >
          {selected ? (
            <>
              <label>
                제목
                <input value={selected.name} readOnly />
              </label>
              <dl>
                <dt>주기</dt>
                <dd>{label(selected.kind)}</dd>
                <dt>실행 시간</dt>
                <dd>{selected.local_time}</dd>
                <dt>요일</dt>
                <dd>{selected.weekdays?.join(", ") || "설정 없음"}</dd>
                <dt>상태</dt>
                <dd>
                  <Badge value={selected.status} />
                </dd>
              </dl>
              <div className="mg-next">
                <Clock3 />
                <span>
                  {selected.status === "active"
                    ? "다음 실행 예정"
                    : "저장된 실행 시각 · 일시 정지"}
                  <strong>{date(selected.next_run_at)}</strong>
                </span>
              </div>
              <Action
                c={c}
                id="scheduler_state"
                context={{
                  schedule_id: selected.id,
                  revision: selected.revision,
                }}
              >
                활성화 · 정지 검토
              </Action>
              <p className="mg-muted">{['news_images', 'news_shorts', 'character_shorts', 'trend_shorts'].includes(String(selected.automationMode))
                ? '시간을 바꾸려면 이 예약을 정지하고 새 예약을 만드세요.'
                : '편집 창에서 저장합니다. 저장만으로 예약을 활성화하지 않습니다.'}</p>
            </>
          ) : (
            <Empty>예약 선택 대기</Empty>
          )}
        </Panel>}
      </div>
      <Panel title="예약 실행 기록" className="mg-run-history">

        {createError && !creating && <p role="alert">{createError}</p>}
        <div className="mg-table-scroll">
          <table>
            <thead>
              <tr>
                <th>실행 시간</th>
                <th>예약</th>
                <th>상태</th>
                <th>결과 요약</th>
                <th>검토</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((x) => (
                <tr key={x.id}>
                  <td>{date(x.created_at)}</td>
                  <td>
                    {x.status === 'interrupted' && rows.find(s=>s.id===x.schedule_id)?.automationMode === 'character_shorts' &&
                      <button disabled={saving} onClick={()=>void continueCharacter(String(x.id))}>저장 대본으로 계속</button>}
                    {x.scheduleName || rows.find((s) => s.id === x.schedule_id)?.name ||
                      x.schedule_id}
                  </td>
                  <td>
                    <Badge value={x.status} />
                  </td>
                  <td>{x.progress ? <div className="mg-run-progress" role="status">
                    <div><span>{x.progress.label}</span>{typeof x.progress.percent === 'number' &&
                      <strong>{x.progress.completed}/{x.progress.total} · {x.progress.percent}%</strong>}</div>
                    {typeof x.progress.percent === 'number'
                      ? <progress aria-label={String(x.progress.label)} max={100} value={x.progress.percent} />
                      : <progress aria-label={String(x.progress.label)} />}
                  </div> : (x.message || "기록 없음")}
                    {x.costApproval && <div role="status">
                      {typeof x.costApproval.position === 'number' ? `장면 ${x.costApproval.position + 1} · ` : ''}
                      {['scene_image','cast_image'].includes(x.costApproval.stage) ? '이미지 예상 최대 비용' : '이번 단계 예상 비용'} US${String(x.costApproval.quoteUsd)}</div>}
                    {x.costApproval?.basis === 'published_payg_reference' && <p className="mg-muted">
                      ElevenLabs 공개 종량 요금 기준 · {String(x.costApproval.characters)}자 · 실제 청구액은 요금제와 크레딧에 따라 달라집니다.
                    </p>}
                    {Array.isArray(x.results) && x.results.map((result: {url: string; title: string}) => {
                      const url=safeMedia(result.url);
                      return url ? <a key={url} href={url} target="_blank" rel="noreferrer" className="mg-button">{result.title} 보기 ↗</a> : null;
                    })}
                  </td>
                  <td>
                    {x.costApproval && <button type="button" disabled={saving} onClick={()=>void approveRunCost(x)}>
                      표시된 비용 승인 · 계속 제작
                    </button>}
                    {x.costApproval?.stage === 'scene_video' && <button type="button" disabled={saving}
                      onClick={()=>void refreshSceneCost(x)}>만료된 견적 다시 확인</button>}
                    {!['running','dispatching','queued'].includes(String(x.status)) &&
                      <button disabled={saving} onClick={()=>void hideRun(x)}>기록 삭제</button>}
                    {['running','dispatching','queued','waiting_review'].includes(x.status) && <Action
                      c={c}
                      id="scheduler_command_cancel"
                      context={{ run_id: x.id, revision: x.revision }}
                    >
                      취소 검토
                    </Action>}
                    {['failed','blocked','skipped','interrupted','cancelled'].includes(x.status) && <Action
                      c={c}
                      id="scheduler_command_retry"
                      disabled={/unknown|running/.test(x.status)}
                      context={{ run_id: x.id, revision: x.revision }}
                    >
                      재시도 검토
                    </Action>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!runs.length && (
          <Empty>아직 실행된 예약이 없습니다.</Empty>
        )}
      </Panel>
    </>
  );
}
