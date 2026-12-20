import { VideoCovers } from "../VideoCovers";
import { useEffect, useRef, useState } from 'react';
import { ArrowLeft, Clapperboard, Sparkles } from 'lucide-react';
import { useStudio } from './shared';
import { ElevenVoicePicker } from './ElevenVoicePicker';
import { nfTrendChoice, nfTrendSceneLabel } from './trendStatus';
import * as React from 'react';
import { createEditorialRecovery, type EditorialRun } from './editorialRecovery';

const EditorialRecovery = createEditorialRecovery(React);


type Run = { id: string; schedule_id: string; status: string; message?: string; progress?: { label?: string; sceneCount?: number; estimatedSeconds?: number; detail?:string; completed?: number; total?: number; percent?: number; steps?: {label:string; state:'done'|'active'|'pending'|'stopped'}[]; reviews?: {id:string; reason:string; similarity?:string; unsupported?:boolean}[] }; results?: { title?: string; url?: string; kind?: string }[] };
type Automation = { csrfToken?: string; schedulerStatus?: { running?: boolean; error?: string }; collections?: { runs?: (Run & {draftRetryRevision?:number})[]; schedules?: {id:string; automationMode?:string}[] } };
type Candidate = { video_id: string; title: string; channel: string; views: number | null; subscribers: number | null; views_per_subscriber: number | null; duration: number | null };
type PromotionQuote = { request_id: string; quote_token: string; estimate_usd: string; currency: string; candidate_count: number; provider: string; model: string };
type StartReview = { reference:string; narration:boolean; review_token:string; minimum:string; maximum:string; limit:string; model:string; analysis:string; image:string; quality:string; art_style:string; restyle_source:string; seconds:number|null };
type StyleOption = {id:string; label:string};
type RemainingScenes = {run_id:string; position:number; revision:number; caps:string[]; available:string;
  image_count:number; image_max:string; lines:Record<string,string>; binding:string};
const SEARCH_KEY = 'newsflow.trend.search.v1';
type SavedSearch = { topic: string; candidates: Candidate[] | null; reference: string; filterVersion: number };
function loadSearch(): SavedSearch {
  const empty = { topic: '', candidates: null, reference: '', filterVersion: 0 };
  try {
    const saved = JSON.parse(localStorage.getItem(SEARCH_KEY) || 'null');
    if (!saved || typeof saved.topic !== 'string' || saved.topic.length > 120 ||
        !(saved.candidates === null || Array.isArray(saved.candidates) && saved.candidates.length <= 50)) return empty;
    const validNumber = (n: unknown) => n === null || typeof n === 'number' && Number.isFinite(n) && n >= 0;
    if (saved.candidates?.some((item: Candidate) => !item || typeof item.video_id !== 'string' ||
        !/^[A-Za-z0-9_-]{11}$/.test(item.video_id) || typeof item.title !== 'string' || item.title.length > 300 ||
        typeof item.channel !== 'string' || item.channel.length > 200 ||
        !validNumber(item.views) || !validNumber(item.subscribers) || !validNumber(item.views_per_subscriber) ||
        !validNumber(item.duration))) return empty;
    return { topic: saved.topic, candidates: saved.candidates, filterVersion: saved.filterVersion === 1 ? 1 : 0,
             reference: saved.candidates?.some((item: Candidate) => item.video_id === saved.reference) ? saved.reference : '' };
  } catch { return empty; }
}

function ReferenceThumbnail({ videoId, title }: { videoId: string; title: string }) {
  const [failed, setFailed] = useState(false);
  return <div className="trend-thumbnail">{failed ? <span>미리보기 없음</span> :
    <img src={`/api/trend/thumbnails/${encodeURIComponent(videoId)}`} loading="lazy"
         alt={`${title} 원본 썸네일`} onError={() => setFailed(true)} />}</div>;
}

export default function TrendStudio({ onNavigate }: { onNavigate: (page: string) => void }) {
  const voiceController = useStudio('trend-voice');
  const [savedSearch] = useState(loadSearch);
  const [topic, setTopic] = useState(savedSearch.topic);
  const [view, setView] = useState<Automation | null>(null);
  const [youtube, setYoutube] = useState<'checking' | 'connected' | 'missing' | 'error'>('checking');
  const [schedule, setSchedule] = useState(() => {
    const saved = sessionStorage.getItem('trend-studio-schedule') || localStorage.getItem('trend-studio-schedule') || '';
    return saved === '__new__' ? '' : saved;
  });
  const restored = useRef(false);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [narrationEnabled, setNarrationEnabled] = useState(true);
  const [autoNarrator, setAutoNarrator] = useState(true);
  const [voiceReady, setVoiceReady] = useState(false);
  const [searching, setSearching] = useState(false);
  const [searchNotice, setSearchNotice] = useState('');
  const [promotionQuote, setPromotionQuote] = useState<PromotionQuote | null>(null);
  const [promotionUnavailable, setPromotionUnavailable] = useState(false);
  const [reviewingPromotion, setReviewingPromotion] = useState(false);
  const [candidates, setCandidates] = useState<Candidate[] | null>(savedSearch.candidates);
  const [filterVersion, setFilterVersion] = useState(savedSearch.filterVersion);
  const [reference, setReference] = useState(savedSearch.reference);
  const [review, setReview] = useState<StartReview | null>(null);
  const [styles, setStyles] = useState<StyleOption[]>([]);
  const [style, setStyle] = useState('');
  const [replacement, setReplacement] = useState('');
  const [originalStyle, setOriginalStyle] = useState('');
  const [originalStyleId, setOriginalStyleId] = useState('');
  const [styleError, setStyleError] = useState('');
  const [replacementQuote, setReplacementQuote] = useState<StartReview | null>(null);
  const submitting = useRef(false);
  useEffect(() => setReview(null), [reference, topic, narrationEnabled, style]);
  const rankedCandidates = candidates && candidates.filter(item => item.subscribers === null || item.subscribers <= 10_000_000).sort((a, b) =>
    (a.views_per_subscriber === null ? 1 : 0) - (b.views_per_subscriber === null ? 1 : 0) ||
    (b.views !== null && b.subscribers ? b.views / b.subscribers : 0) -
      (a.views !== null && a.subscribers ? a.views / a.subscribers : 0) ||
    (b.views ?? 0) - (a.views ?? 0));
  useEffect(() => {
    try { localStorage.setItem(SEARCH_KEY, JSON.stringify({ topic, candidates, reference, filterVersion })); } catch { /* storage may be unavailable */ }
  }, [topic, candidates, reference, filterVersion]);
  async function search() {
    if (searching) return;
    setSearching(true); setError(''); setSearchNotice(''); setReference(''); setPromotionQuote(null); setPromotionUnavailable(false);
    try {
      const response = await fetch(`/api/trend/popular?${new URLSearchParams({topic: topic.trim()})}`, { credentials: 'same-origin', cache: 'no-store' });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !Array.isArray(data.items)) throw Error(typeof data.detail === 'string' ? data.detail : '인기 영상을 가져오지 못했습니다.');
      setCandidates(data.items); setFilterVersion(1);
      if (data.ai_promotion_quote && typeof data.ai_promotion_quote.estimate_usd === 'string') setPromotionQuote(data.ai_promotion_quote);
      else if (data.items.length) setPromotionUnavailable(true);
      setSearchNotice(data.search_partial ? '일부 검색 또는 구독자 정보를 가져오지 못해 확인된 결과만 표시합니다.' : `서로 다른 기준으로 후보 ${Number(data.candidate_count || 0)}개를 확인했습니다.`);
    } catch (e) { setCandidates(null); setError(e instanceof Error ? e.message : '검색을 완료하지 못했습니다.'); }
    finally { setSearching(false); }
  }
  async function reviewPromotion() {
    if (!promotionQuote || reviewingPromotion || !view?.csrfToken) return;
    const quote = promotionQuote;
    setPromotionQuote(null); setReviewingPromotion(true); setError('');
    try {
      const body = new URLSearchParams({csrf_token:view.csrfToken,request_id:quote.request_id,
        quote_token:quote.quote_token,consent:'true'});
      const response = await fetch('/api/trend/promotion-review', {method:'POST',credentials:'same-origin',body});
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !Array.isArray(data.excluded_video_ids)) throw Error(typeof data.detail === 'string' ? data.detail : 'AI 광고 판별을 완료하지 못했습니다.');
      const removed = new Set<string>(data.excluded_video_ids);
      setCandidates(current => current?.filter(item => !removed.has(item.video_id)) ?? null);
      if (removed.has(reference)) setReference('');
      setSearchNotice(`AI 판별에서 광고 가능성이 명확한 영상 ${removed.size}개를 제외했습니다.`);
    } catch (e) { setError(e instanceof Error ? e.message : 'AI 광고 판별 결과를 확인하지 못했습니다.'); }
    finally { setReviewingPromotion(false); }
  }
  const statusVersion = useRef(0);
  async function refresh(target = schedule, discover = !restored.current || !target) {
    const version = ++statusVersion.current;
    try {
      const load = async (scope:string): Promise<Automation> => {
        const response = await fetch('/api/studio/modules/automation?' + new URLSearchParams({section:'trend-status',schedule:scope}), { credentials: 'same-origin', cache: 'no-store' });
        if (!response.ok) throw Error('제작 상태를 불러오지 못했습니다.');
        return response.json();
      };
      let next = await load(discover ? '' : target);
      if (statusVersion.current !== version) return;
      if (discover) {
        const latest = next.collections?.runs?.[0];
        const stored = sessionStorage.getItem('trend-studio-schedule') || localStorage.getItem('trend-studio-schedule') || '';
        const choice = nfTrendChoice(latest, stored, sessionStorage.getItem('trend-dismissed-run') || localStorage.getItem('trend-dismissed-run'));
        if (!latest && choice) {
          next = await load(choice);
          if (statusVersion.current !== version) return;
        }
        const actual = latest || next.collections?.runs?.length ? choice : '';
        restored.current = true;
        if (actual !== schedule) {
          setSchedule(actual);
          if (actual) {
            sessionStorage.setItem('trend-studio-schedule', actual);
            localStorage.setItem('trend-studio-schedule', actual);
          }
        }
      }
      setView(next);
    } catch (e) { if (statusVersion.current === version) setError(e instanceof Error ? e.message : '연결을 확인하세요.'); }
  }
  useEffect(() => {
    void fetch('/api/studio/modules/publishing?section=accounts', { credentials: 'same-origin', cache: 'no-store' })
      .then(response => { if (!response.ok) throw Error(); return response.json(); })
      .then(data => {
        if (!Array.isArray(data?.collections?.accounts)) throw Error();
        setYoutube(data.collections.accounts.some((account: {platform?: string; status?: string; api_ready?: boolean}) => account.platform === 'youtube' && account.status === 'connected' && account.api_ready === true) ? 'connected' : 'missing');
      }).catch(() => setYoutube('error'));
  }, []);
  const run = view?.collections?.runs?.find(item => item.schedule_id === schedule);
  const completedId = run?.status === 'completed' ? run.id : '';
  useEffect(() => {
    const controller = new AbortController();
    setOriginalStyle(''); setOriginalStyleId(''); setReplacement(''); setReplacementQuote(null); setStyleError('');
    fetch('/api/trend/art-styles?' + new URLSearchParams({run_id: completedId}), {signal:controller.signal})
      .then(async response => {
        const data = await response.json();
        if (!response.ok) throw Error(data.detail || '그림체를 불러오지 못했습니다.');
        if (!controller.signal.aborted) { setStyles(data.styles); setOriginalStyle(data.current || ''); setOriginalStyleId(data.current_id || ''); }
      }).catch(e => { if (!controller.signal.aborted) setStyleError(e.message); });
    return () => controller.abort();
  }, [completedId]);
  useEffect(() => {
    void refresh(schedule);
    const onFocus = () => { void refresh(schedule, true); };
    window.addEventListener('focus', onFocus);
    return () => { ++statusVersion.current; window.removeEventListener('focus', onFocus); };
  }, [schedule]);
  useEffect(() => {
    if (!schedule || (run && ['completed','failed','cancelled','interrupted','blocked','skipped'].includes(run.status))) return;
    let active = true;
    let timer: number;
    const poll = async () => {
      if (!document.hidden) await refresh(schedule);
      if (active) timer = window.setTimeout(poll, 10000);
    };
    timer = window.setTimeout(poll, 10000);
    return () => { active = false; window.clearTimeout(timer); };
  }, [schedule, run?.status]);
  const [editorialRun, setEditorialRun] = useState<EditorialRun|null>(null);
  const [remaining, setRemaining] = useState<RemainingScenes | null>(null);
  const [resumeError, setResumeError] = useState('');
  useEffect(() => {
    setRemaining(null);
    setEditorialRun(null);
    setResumeError('');
    if (!run || !['failed','interrupted'].includes(run.status)) return;
    const controller = new AbortController();
    fetch('/api/trend/runs/' + run.id + '/remaining-scenes', {signal:controller.signal, cache:'no-store'})
      .then(async response => {
        if (!response.ok) throw Error();
        const data = await response.json();
        if (!controller.signal.aborted) { setRemaining(data.review); setEditorialRun(data.editorial || null); }
      })
      .catch(() => { if (!controller.signal.aborted) setResumeError('남은 장면 정보를 불러오지 못했습니다.'); });
    return () => controller.abort();
  }, [run?.id, run?.status, run?.message]);
  async function resumeScenes() {
    if (!remaining || remaining.run_id !== run?.id || submitting.current || !view?.csrfToken) return;
    submitting.current = true;
    setBusy(true);
    setResumeError('');
    try {
      const body = new URLSearchParams({csrf_token:view.csrfToken, revision:String(remaining.revision),
        binding:remaining.binding, consent:'true'});
      const response = await fetch('/api/trend/runs/' + remaining.run_id + '/remaining-scenes', {method:'POST', body});
      if (!response.ok) throw new Error((await response.json()).detail || '장면 제작 상태를 확인하세요.');
      setRemaining(null);
      await refresh();
    } catch (err) { setResumeError(err instanceof Error ? err.message : '제작 상태를 확인하세요.'); }
    finally { submitting.current = false; setBusy(false); }
  }
  async function resumeDraft() {
    if (!run?.draftRetryRevision || !view?.csrfToken || submitting.current) return;
    submitting.current = true;
    setBusy(true); setResumeError('');
    try {
      const body = new URLSearchParams({csrf_token:view.csrfToken,revision:String(run.draftRetryRevision)});
      const response = await fetch('/schedules/runs/' + run.id + '/retry', {
        method:'POST', credentials:'same-origin', redirect:'manual', body
      });
      if (response.type !== 'opaqueredirect' && !response.ok) {
        const result = await response.json().catch(() => ({}));
        throw new Error(result.detail || '대본 재개 상태를 확인하세요.');
      }
      await refresh();
    } catch (err) { setResumeError(err instanceof Error ? err.message : '대본 재개 상태를 확인하세요.'); }
    finally { submitting.current = false; setBusy(false); }
  }
  const videoMaximum = remaining?.caps.reduce((sum, cap) => sum + Number(cap), 0) ?? 0;
  const displayMessage = run?.message === '예약한 콘텐츠를 제작하고 있습니다.' ? '쇼츠를 제작하고 있습니다.' : run?.message;
  async function start(approved?: StartReview) {
    const selected = rankedCandidates?.find(item => item.video_id === reference);
    if (submitting.current || !view?.csrfToken || !selected) return;
    if (approved && (approved.reference !== reference || approved.narration !== narrationEnabled || approved.art_style !== style)) return;
    submitting.current = true;
    setBusy(true); setError('');
    try {
      const body = new URLSearchParams({ csrf_token: view.csrfToken, topic: (topic.trim() || selected.title).slice(0, 120), reference_video_id: selected.video_id, local_time: '00:00', platforms: 'youtube', consent: 'true', run_once: 'true', narration_enabled: String(narrationEnabled) });
      body.set('auto_narrator', String(narrationEnabled && autoNarrator));
      body.set('preview_only', String(!approved));
      body.set('art_style', style);
      body.set('consent', String(!!approved));
      if (approved) body.set('review_token', approved.review_token);
      setReview(null);
      const response = await fetch('/api/schedules/trend-shorts', { method: 'POST', credentials: 'same-origin', body });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '제작을 시작하지 못했습니다.');
      if (!approved) {
        if (!data.review_token || data.reference !== reference || data.narration !== narrationEnabled) throw Error('제작 견적을 다시 확인하세요.');
        setReview(data);
      } else {
        setSchedule(String(data.id)); sessionStorage.setItem('trend-studio-schedule', String(data.id)); localStorage.setItem('trend-studio-schedule', String(data.id));
      }
    } catch (e) { setError(e instanceof Error ? e.message : '제작을 시작하지 못했습니다.'); }
    finally { submitting.current = false; setBusy(false); }
  }
  async function restyle() {
    if (!completedId || submitting.current || !view?.csrfToken) return;
    const quote = replacementQuote?.art_style === replacement && replacementQuote.restyle_source === completedId ? replacementQuote : null;
    submitting.current = true; setBusy(true); setStyleError('');
    try {
      const body = new URLSearchParams({csrf_token:view.csrfToken, topic:'그림체 변경', local_time:'00:00',
        run_once:'true', restyle_source:completedId, art_style:replacement,
        preview_only:String(!quote), consent:String(!!quote), review_token:quote?.review_token || ''});
      const response = await fetch('/api/schedules/trend-shorts', {method:'POST', credentials:'same-origin', body});
      const data = await response.json();
      if (!response.ok) throw Error(data.detail || '새 버전 제작을 시작하지 못했습니다.');
      if (!quote) {
        if (!data.review_token || data.restyle_source !== completedId || data.art_style !== replacement) throw Error('그림체 견적을 다시 확인하세요.');
        setReplacementQuote(data);
      } else {
        setReplacementQuote(null); setSchedule(String(data.id));
        sessionStorage.setItem('trend-studio-schedule', String(data.id)); localStorage.setItem('trend-studio-schedule', String(data.id));
      }
    } catch (err) { setReplacementQuote(null); setStyleError(err instanceof Error ? err.message : '새 버전 제작을 확인하세요.'); }
    finally { submitting.current = false; setBusy(false); }
  }
  return <div className="trend-studio">
    <button className="trend-back" onClick={() => onNavigate('create')}><ArrowLeft size={16} /> 콘텐츠 제작</button>
    <header><span className="trend-studio-icon"><Clapperboard size={25} /></span><div><h1>트렌드 쇼츠 제작실</h1><p>인기 영상의 음성과 전개를 참고해 새로운 쇼츠를 만듭니다.</p></div></header>
    <div className="trend-studio-grid"><section className="trend-panel">
      <h2><Sparkles size={18} /> 인기 영상 찾기</h2>
      <label htmlFor="trend-topic">주제 검색 (선택)</label>
      <input id="trend-topic" value={topic} maxLength={120} onChange={e => { setTopic(e.target.value); setReference(''); setCandidates(null); }} placeholder="예: 여행, 일상, 반려동물" />
      <button className="trend-reserve" disabled={searching || youtube !== 'connected'} onClick={() => void search()}>{searching ? '검색 중…' : '인기 영상 찾기'}</button>
      <details className="trend-search-info"><summary>검색 기준</summary><p>최근 30일의 조회수순·최신순·관련성순 후보를 최대 150개까지 모은 뒤, 3분 이내 영상을 조회수 ÷ 구독자 수 순으로 최대 50개 표시합니다. 구독자 1,000만 명 초과 채널과 명백한 광고·공식 제품 홍보는 제외합니다. 비공개 채널은 비율 미확인으로 표시하며, Shorts가 아닌 짧은 영상도 포함될 수 있습니다.</p></details>
      {searchNotice && <p role="status">{searchNotice}</p>}
      {candidates && filterVersion !== 1 && <p role="status">이전 검색 결과입니다. 새 기준을 적용하려면 인기 영상을 다시 찾아 주세요.</p>}
      {rankedCandidates && <p role="status">검색 결과 {rankedCandidates.length}개</p>}
      {promotionQuote && <div className="trend-ai-promotion"><span>제목·설명을 {promotionQuote.provider === 'claude_api' ? 'Claude' : 'OpenAI'} ({promotionQuote.model})로 확인 · 예상 최대 US${promotionQuote.estimate_usd}</span><button className="trend-reserve" disabled={!view?.csrfToken || reviewingPromotion} onClick={() => void reviewPromotion()}>비용 승인 후 AI 광고 제외</button></div>}
      {promotionUnavailable && <p role="status">AI 광고 판별을 사용하려면 AI 모델과 예상 비용 설정을 확인하세요. 기본 광고 필터는 적용됐습니다.</p>}
      {reviewingPromotion && <p role="status">AI가 광고성 영상을 확인하고 있습니다…</p>}
      {rankedCandidates && <div className="trend-candidates">{rankedCandidates.length === 0 ? <p>검색 결과가 없습니다. 다른 주제로 검색해 주세요.</p> : rankedCandidates.map((item, index) => <article className="trend-candidate" key={item.video_id}><label><input type="radio" name="trend-reference" value={item.video_id} checked={reference === item.video_id} onChange={() => setReference(item.video_id)} /><ReferenceThumbnail videoId={item.video_id} title={item.title} /><span><strong>{index + 1}. {item.title}</strong><small>{item.channel} · {item.duration === null ? '길이 미공개' : `${Math.floor(item.duration / 60)}:${String(Math.floor(item.duration % 60)).padStart(2, '0')}`} · 조회 {item.views === null ? '미공개' : `${item.views.toLocaleString()}회`} · 구독 {item.subscribers === null ? '미공개' : `${item.subscribers.toLocaleString()}명`}{item.views_per_subscriber === null ? '' : ` · 구독자 대비 ${item.views_per_subscriber.toLocaleString()}배`}</small></span></label><a href={`https://www.youtube.com/watch?v=${item.video_id}`} target="_blank" rel="noopener noreferrer">원본 보기 ↗</a></article>)}</div>}
      <label htmlFor="trend-art-style">그림체</label>
      <select id="trend-art-style" value={style} disabled={busy} onChange={e => setStyle(e.target.value)}>
        <option value="">이야기에 맞게 자동 선택</option>
        {styles.map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
      </select>
      <div className="trend-narration-settings">
        <label className="trend-narration-toggle"><input type="checkbox" checked={narrationEnabled} onChange={e => setNarrationEnabled(e.target.checked)} /><span>내레이션 사용</span></label>
        <small>{narrationEnabled ? '내레이션과 자막을 함께 만듭니다.' : '장면 소리와 대사를 살리고, 필요한 대사 자막만 영상 생성 후에 넣습니다.'}</small>
      </div>
      {narrationEnabled && <label>내레이션 목소리<select value={autoNarrator ? 'auto' : 'manual'} onChange={e => {setAutoNarrator(e.target.value === 'auto'); setReview(null);}}>
        <option value="auto">영상에 맞게 자동 선택</option><option value="manual">직접 선택</option></select></label>}
      {narrationEnabled && !autoNarrator && <details className="news-settings-detail"><summary>🎧 내레이션 목소리 듣고 선택</summary>
        {voiceController.view ? <ElevenVoicePicker c={voiceController} onReady={setVoiceReady}/> :
          <p role="status">{voiceController.error || '목소리 설정을 불러오는 중입니다.'}</p>}
      </details>}
      {narrationEnabled && !autoNarrator && !voiceReady && <p role="status">내레이션 목소리를 듣고 선택해 주세요.</p>}
      {youtube === 'missing' && <div className="trend-connection" role="status"><strong>YouTube 연결이 필요합니다.</strong><p>인기 영상의 공개 정보를 검색하려면 YouTube 채널을 연결해 주세요.</p><button className="trend-reserve" onClick={() => { history.pushState({}, '', '/studio/settings?tab=accounts&platform=youtube'); window.dispatchEvent(new PopStateEvent('popstate')); }}>YouTube 연결하기</button></div>}
      {youtube === 'error' && <p className="trend-error" role="alert">YouTube 연결 상태를 확인하지 못했습니다. 설정에서 다시 확인해 주세요.</p>}
      {view && !view.schedulerStatus?.running && <p role="status">제작 실행기에 연결되지 않아 새 쇼츠를 시작할 수 없습니다.</p>}
      {review && review.reference === reference && review.narration === narrationEnabled && <section aria-label="이번 쇼츠 제작 비용">
        <h3>제작 비용 확인</h3><strong>{rankedCandidates?.find(item => item.video_id === reference)?.title}</strong>
        <p>{review.model} · 15~60초 영상 예상 US${review.minimum}~{review.maximum}</p>
        <p>내레이션 {review.narration ? '켜짐 · ElevenLabs' : '꺼짐'} · YouTube 게시 초안</p>
        <p>참고 분석·주제·대본의 응답 형식 오류는 이 한도 안에서 단계별 1회 자동 교정합니다.</p>
        <small>영상은 소리 포함 공개 단가 범위로 계산했습니다. 음성 전사, {review.analysis} 대본 분석, {review.image} 장면 이미지, 검수{review.narration ? ', 내레이션' : ''} 비용은 별도입니다. 전체 작업의 설정 한도는 US${review.limit}입니다.</small>
      </section>}
      <div className="trend-actions"><button className="trend-start" disabled={busy || (narrationEnabled && !autoNarrator && !voiceReady) || !rankedCandidates?.some(item => item.video_id === reference) || !view?.csrfToken || !view.schedulerStatus?.running || youtube !== 'connected' || (!!schedule && run?.status !== 'completed')} onClick={() => void start(review ?? undefined)}>{busy ? '처리 중…' : review ? '비용 승인하고 쇼츠 만들기' : '쇼츠 만들기 · 비용 확인'}</button></div>
      <small className="trend-draft-note">완성 후 게시 초안으로 보관됩니다.</small>
      {error && <p className="trend-error" role="alert">{error}</p>}
    </section><section className="trend-panel trend-result"><h2>제작 상태</h2>{nfTrendSceneLabel(run) ? <p className="trend-plan-duration" role="status">{nfTrendSceneLabel(run)}</p> : null}
      {!schedule ? <p>인기 영상에서 참고할 영상을 선택하세요. 제작 비용을 확인하고 승인하면 시작됩니다.</p> : !run ? <p role="status">제작을 준비 중입니다. 잠시 후 자동으로 시작합니다.</p> : remaining?.run_id === run.id && ['failed','interrupted'].includes(run.status) ? null : <div role="status"><strong>{run.progress?.label || displayMessage || run.status}</strong>{typeof run.progress?.percent === 'number' && <progress value={run.progress.percent} max={100} />}
        {!!run.progress?.steps?.length && <ol className="trend-steps" aria-label="제작 단계">{run.progress.steps.map((step, index) => <li key={step.label} className={`trend-step is-${step.state}`}><span className="trend-step-number">{step.state === 'done' ? '✓' : index + 1}</span><span>{step.label}</span><small>{({done:'완료',active:'진행 중',pending:'대기',stopped:'확인 필요'} as const)[step.state]}</small></li>)}</ol>}
        {run.progress?.detail ? <p>{run.progress.detail}</p> : displayMessage && displayMessage !== run.progress?.label && run.progress?.label && <p>{displayMessage}</p>}{!!run.progress?.reviews?.length && <div className="trend-review-reasons"><p>AI가 남긴 평가 이유입니다. 유사성 판정은 AI의 판단이며, 선택한 새 주제와 일치하는 것만으로 원본과 유사하다는 뜻은 아닙니다.</p>{run.progress.reviews.map(r=><p key={r.id}><strong>후보 {r.id}</strong> · {r.similarity==='high'?'원본 유사성 높음':'원본 유사성 '+(r.similarity??'미확인')}{r.unsupported?' · 근거 없는 사실 주장 가능성':''}<br/>{r.reason}</p>)}</div>}{run.results?.map((item, i) => item.url && /^\/video\/jobs\/\d+\/file$/.test(item.url) && item.kind === 'video' ? <div className="trend-result-video" key={i}><h3>완성 영상</h3><video controls playsInline preload="metadata" src={item.url} aria-label="완성된 쇼츠 영상"/><a href={item.url} download>영상 저장</a><VideoCovers url={item.url}/></div> : null)}</div>}
      {!schedule && view?.collections?.runs?.[0] && <button className="trend-reserve" onClick={() => {
        const id = view.collections!.runs![0].schedule_id;
        sessionStorage.setItem('trend-studio-schedule', id); localStorage.setItem('trend-studio-schedule', id);
        setSchedule(id);
      }}>이전 작품 상태 보기</button>}
      {editorialRun && editorialRun.id === run?.id && view?.csrfToken && <EditorialRecovery run={editorialRun} csrfToken={view.csrfToken}/>}
      {remaining && remaining.run_id === run?.id && ['failed','interrupted'].includes(run.status) && <section aria-label="남은 장면 제작">
        <strong>{remaining.position + 1}번 장면부터 재개 가능 · {remaining.position}개 장면 보관</strong>
        <p>남은 영상 {remaining.caps.length}개 최대 US${videoMaximum.toFixed(4)}
          {remaining.image_count > 0 && <> · 이미지 {remaining.image_count}장 최대 US${Number(remaining.image_max).toFixed(4)}</>}</p>
        {Object.entries(remaining.lines).map(([i, line]) => <p key={i}>{Number(i)+1}번 대사 · {line}</p>)}
        {Math.round(videoMaximum * 1e6) <= Math.round(Number(remaining.available) * 1e6)
          ? <button className="trend-start" disabled={busy || !view?.csrfToken} onClick={() => void resumeScenes()}>비용 확인 후 남은 장면 이어 만들기</button>
          : <p>남은 영상 제작 한도 US${Number(remaining.available).toFixed(4)}를 초과합니다.</p>}
      </section>}
      {!!run?.draftRetryRevision && <button className="trend-start" disabled={busy || !view?.csrfToken} onClick={() => void resumeDraft()}>기존 한도에서 대본 후보만 다시 요청 · 제작 계속</button>}
      {resumeError && <p role="alert">{resumeError}</p>}
      {completedId && originalStyle && <section aria-label="그림체 변경">
        <p><strong>이 영상의 그림체</strong><br/>{originalStyle}</p>
        <label htmlFor="trend-replacement-style">같은 대본으로 다시 만들기</label>
        <select id="trend-replacement-style" value={replacement} disabled={busy} onChange={e => {setReplacement(e.target.value); setReplacementQuote(null); setStyleError('');}}>
          <option value="">원본 그림체 유지</option>
          {styles.filter(option => option.id !== originalStyleId).map(option => <option key={option.id} value={option.id}>{option.label}</option>)}
        </select>
        {replacementQuote && <p role="status">{replacementQuote.seconds}초 기준 영상 예상 US${replacementQuote.minimum}~{replacementQuote.maximum} · 장면 연출·이미지·검수{replacementQuote.narration ? '·내레이션' : ''} 비용 별도 · 전체 한도 US${replacementQuote.limit}</p>}
        <button className="trend-reserve" disabled={busy || !view?.csrfToken || !view.schedulerStatus?.running} onClick={() => void restyle()}>
          {busy ? '처리 중…' : replacementQuote ? '비용 승인하고 새 버전 만들기' : '다시 만들기 · 비용 확인'}
        </button>
      </section>}
      {styleError && <p role="alert">{styleError}</p>}
      {run && ['completed', 'failed', 'cancelled', 'interrupted', 'blocked', 'skipped'].includes(run.status) && <button className="trend-reserve" onClick={() => { sessionStorage.setItem('trend-dismissed-run',run.id); localStorage.setItem('trend-dismissed-run',run.id); sessionStorage.setItem('trend-studio-schedule','__new__'); localStorage.setItem('trend-studio-schedule', '__new__'); setSchedule(''); }}>새 쇼츠 만들기</button>}
    </section></div>
  </div>;
}
