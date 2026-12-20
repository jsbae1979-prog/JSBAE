import { useCallback, useEffect, useRef, useState } from "react";
import { Panel, PlatformIcon } from "./shared";
import { RefreshCw, Play } from "lucide-react";
import "./youtube-accounts.css";

import { youtubeChannelName } from "./youtubeChannels";

type Channel = { channel_handle?: string; channel_title?: string; requested_channel?: string; returned_channel?: string; id: number; label: string; channel_id?: string; status: string; ready: boolean; message?: string; refresh_needed?: boolean };
type Connection = { client_configured: boolean; storage_supported: boolean; guest_login?: boolean; pending: boolean; accounts: Channel[] };

export default function YouTubeAccounts({ csrf, enabled }: { csrf: string; enabled: boolean }) {
  const [state, setState] = useState<Connection | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [awaitingGoogle, setAwaitingGoogle] = useState(false);
  const [consent, setConsent] = useState(false);
  const [target, setTarget] = useState("");
  const [email, setEmail] = useState("");
  const [guestLogin, setGuestLogin] = useState(false);
  const [selected, setSelected] = useState<number | "new" | null>(null);
  const [managed, setManaged] = useState<number | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const lock = useRef(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const load = useCallback(async () => {
    const r = await fetch("/api/youtube/status", { credentials: "same-origin", cache: "no-store" });
    if (!r.ok) throw Error("status_unavailable");
    const data: Connection = await r.json();
    setState(data);
    return data;
  }, []);
  useEffect(() => { let active = true; load().catch(() => { if(active) setError("연결 상태를 불러오지 못했습니다. 상태 새로고침을 눌러 주세요."); }); return () => { active=false; }; }, [load]);
  // Local status reads only. Opening the screen never starts Google authentication.
  useEffect(() => {
    if (!state?.pending) return;
    const timer = window.setInterval(() => { load().catch(() => setError("연결 상태 확인이 중단됐습니다. 상태 새로고침을 눌러 주세요.")); }, 3000);
    return () => window.clearInterval(timer);
  }, [state?.pending, load]);
  async function refresh() {
    setError("");
    try { await load(); } catch { setError("연결 상태를 불러오지 못했습니다."); }
  }
  async function send(path: string, values: Record<string,string>, success: string) {
    if (lock.current || !enabled || !csrf) return;
    lock.current=true; setBusy(true); setError(""); setMessage(""); setAwaitingGoogle(false);
    try {
      const r = await fetch(path, { method:"POST", credentials:"same-origin", headers:{Accept:"application/json"}, body:new URLSearchParams({...values,csrf_token:csrf}) });
      if(!r.ok) { setError(path === '/youtube/client' ? (r.status === 422 ? '설정 파일을 저장하지 못했습니다. Google 데스크톱 앱 JSON과 진행 중인 연결을 확인하세요.' : '설정 파일 저장이 차단됐습니다. 프로그램 연결 상태를 확인하세요.') : '처리를 완료하지 못했습니다. 앱 설정과 연결 상태를 확인하세요. 자동으로 다시 요청하지 않습니다.'); return; }
      const opensGoogle = path === "/youtube/connect" || path.endsWith("/reopen");
      setAwaitingGoogle(opensGoogle); setMessage(opensGoogle ? "" : success); setConsent(false);
      if (path === "/youtube/connect" || path.endsWith("/cancel")) setSelected(null);
      try { await load(); } catch { setError("요청 후 상태를 확인하지 못했습니다. 다시 연결하기 전에 상태를 새로고침하세요."); }
    } catch { setError("응답을 확인하지 못했습니다. 다시 연결하기 전에 상태를 새로고침하세요."); }
    finally { lock.current=false; setBusy(false); }
  }
  async function saveFile() {
    if (!file || busy || state?.pending || !state?.storage_supported) return;
    if(file.size>7000) {setError("Google 데스크톱 앱 JSON 파일을 선택하세요(최대 7KB).");return;}
    try {
      const raw = await file.text();
      const parsed = JSON.parse(raw);
      if(!parsed.installed?.client_id || !parsed.installed?.client_secret) throw Error("invalid");
      await send("/youtube/client",{client_json:raw},"Google 앱 설정을 저장했습니다. 이제 채널을 연결하세요.");
    } catch { setError("Google Cloud에서 내려받은 데스크톱 앱 JSON 파일인지 확인하세요."); }
    finally {setFile(null);if(fileInput.current) fileInput.current.value="";}
  }
  const validTarget = !target.trim() || /^UC[A-Za-z0-9_-]{22}$/.test(target.trim());
  const validEmail = !email.trim() || (!!target.trim() && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim()));
  const canConnect=enabled && !!csrf && !!state?.client_configured && !!state?.storage_supported && !state.pending && !busy && consent && validTarget && validEmail;
  // Unfinished attempts have no channel identity; keep only the most recent
  // visible while preserving every connected channel and all stored records.
  const attempts = (state?.accounts ?? []).filter(a => !a.channel_id && !a.ready);
  const pendingAttempt = attempts.find(a => ['authorizing', 'exchanging', 'refreshing'].includes(a.status));
  const latestAttempt = pendingAttempt ?? attempts.reduce<Channel | undefined>((latest, a) => !latest || a.id > latest.id ? a : latest, undefined);
  const hasConnectedChannel = (state?.accounts ?? []).some(a => a.ready);
  const visibleAccounts = (state?.accounts ?? []).filter(a => a.channel_id || a.ready || (a.id === latestAttempt?.id && (!hasConnectedChannel || !!pendingAttempt)));
  const identifiedChannels = visibleAccounts.filter(a => a.channel_id || a.ready);
  const showForm = !!state && !state.pending && (selected !== null || !identifiedChannels.length);
  const accountId = typeof selected === "number" ? selected : !identifiedChannels.length ? latestAttempt?.id : undefined;
  const failedAddition = latestAttempt?.status === "error" && !!identifiedChannels.length && !state?.pending && !showForm &&
    latestAttempt.id > Math.max(...identifiedChannels.map(a => a.id)) && (!!latestAttempt.requested_channel || !!latestAttempt.returned_channel);
  function openForm(target: number | "new" | null, guest = false) {
    setGuestLogin(guest);
    setManaged(null);
    setSelected(target);
    setTarget(typeof target === "number" ? state?.accounts.find(a => a.id === target)?.requested_channel || "" : "");
    setEmail("");
    setConsent(false);
    setError("");
    setMessage("");
    setAwaitingGoogle(false);
  }
  const refreshButton = <button type="button" className="youtube-refresh" disabled={busy} onClick={refresh} aria-label="연결 상태 새로고침" title="연결 상태 새로고침"><RefreshCw size={16}/></button>;
  return <Panel title="YouTube 채널 연결" className="youtube-connection meta-account-summary">
    {!state && <div className="meta-account-line"><span role="status">연결 상태 확인 중…</span>{refreshButton}</div>}
    {visibleAccounts.map(a => {
      const working = ["authorizing","exchanging","refreshing"].includes(a.status);
      const identified = !!a.channel_id || a.ready;
      return <article className="meta-account-row" key={a.id}>
        <div className="meta-account-line">
          <PlatformIcon id="youtube"/><strong>{identified ? youtubeChannelName(a) : "최근 연결 시도"}</strong>
          <span className="meta-account-state" data-connected={a.ready}>{working ? "연결 중" : a.ready ? "연결됨" : "다시 연결 필요"}</span>
          {identified && !working && (a.ready
            ? <button aria-expanded={managed === a.id} onClick={() => setManaged(managed === a.id ? null : a.id)}>채널 관리</button>
            : <button disabled={busy || state?.pending} onClick={() => openForm(a.id)}>다시 연결</button>)}
        </div>
        {(managed === a.id || !a.ready) && <div className="meta-account-tools">
          {a.channel_id && <small>채널 ID: {a.channel_id}</small>}
          {a.ready && !working && <button type="button" disabled={busy || !enabled || !csrf} onClick={()=>send(`/youtube/connect/${a.id}/profile`,{consent:"true"},"YouTube 채널 정보를 확인했습니다.")}>채널 이름·핸들 확인</button>}
          {!a.ready && a.message && <p>{a.message}</p>}
          {a.ready && !working && <button disabled={busy || state?.pending} onClick={() => openForm(a.id)}>다시 연결</button>}
          {a.status === "authorizing" && <button disabled={busy||!enabled} onClick={()=>send(`/youtube/connect/${a.id}/reopen`,{},"Google 로그인 창을 다시 열었습니다.")}>Google 로그인 창 다시 열기</button>}
          {working && <button disabled={busy||!enabled} onClick={()=>send(`/youtube/connect/${a.id}/cancel`,{},"연결을 취소했습니다.")}>연결 취소</button>}
        </div>}
      </article>;
    })}
    {failedAddition && latestAttempt &&
      <div role="alert"><strong>{latestAttempt.message}</strong>
        {latestAttempt.requested_channel && <p>연결할 채널 ID · {latestAttempt.requested_channel}</p>}
        {latestAttempt.returned_channel && <p>Google 인증 결과 · {latestAttempt.returned_channel}</p>}
        <button type="button" disabled={busy} onClick={() => openForm(latestAttempt.id)}>이 채널 다시 연결</button>
        {state?.guest_login && latestAttempt.returned_channel && <button type="button" disabled={busy} onClick={() => openForm(latestAttempt.id, true)}>게스트 창에서 다시 로그인</button>}
      </div>}
    {state?.pending && <p role="status">{awaitingGoogle ? "Google 창에서 채널 연결을 완료하세요." : "Google 로그인 대기 중"}</p>}
    {!!identifiedChannels.length && !showForm && !state?.pending && <button className="meta-account-add" disabled={busy} onClick={()=>openForm("new")}>YouTube 채널 추가</button>}
    {state && !state.storage_supported && <p role="alert">Windows 보호 저장소를 사용할 수 없어 연결할 수 없습니다.</p>}
    {state && <details open={!state.client_configured}>
      <summary>Google 앱 설정 · {state.client_configured ? "저장됨" : "처음 한 번 필요"}</summary>
      <p>Google Cloud에서 YouTube Data API를 켜고, ‘데스크톱 앱’ OAuth 설정 파일(JSON)을 내려받아 선택하세요.</p>
      <a href="https://console.cloud.google.com/apis/credentials" target="_blank" rel="noopener noreferrer">Google Cloud 설정 열기</a>
      <label>Google 앱 설정 파일<input ref={fileInput} type="file" accept=".json,application/json" disabled={busy||state.pending||!enabled} onChange={e=>setFile(e.target.files?.[0]??null)} /></label>
      <button type="button" disabled={!file||busy||state.pending||!enabled||!csrf||!state.storage_supported} onClick={saveFile}>설정 파일 저장</button>
      <p role="status">{file ? "파일이 선택되었습니다. 설정 파일 저장을 눌러주세요." : state.client_configured ? "Google 앱 설정 파일이 이 PC에 저장되어 있습니다." : "저장된 Google 앱 설정 파일이 없습니다."}</p>
      <small>파일은 이 PC에 암호화해 저장합니다. Google 테스트 앱이면 로그인할 계정을 테스트 사용자로 등록하세요.</small>
    </details>}
    {showForm && state?.client_configured && <>
    {typeof selected === "number" && target && <p>연결할 채널 ID · {target}</p>}
    {guestLogin && <p>Chrome 게스트 창에서 채널 소유자 계정으로 로그인하세요.</p>}
    {typeof selected !== "number" && <details><summary>채널 ID로 연결 대상 지정</summary>
      <label>연결할 YouTube 채널 ID<input value={target} maxLength={24} placeholder="UC로 시작하는 채널 ID" onChange={e=>setTarget(e.target.value)}/></label>
      <label>소유자 Google 계정 이메일 (선택)<input type="email" value={email} maxLength={254} onChange={e=>setEmail(e.target.value)}/></label>
      <small>Google이 승인한 채널 ID가 일치할 때 연결합니다.</small>
    </details>}
    <label className="youtube-consent"><input type="checkbox" checked={consent} disabled={busy||state?.pending} onChange={e=>setConsent(e.target.checked)} />Google 로그인으로 채널 확인·업로드 권한을 연결합니다.</label>
    <button className="mg-primary youtube-connect-button" type="button" disabled={!canConnect} onClick={()=>{if(canConnect) void send("/youtube/connect",{consent:"true",...(accountId?{account_id:String(accountId)}:{}),...(guestLogin?{guest_login:"true"}:{}),...(target.trim()?{expected_channel_id:target.trim()}:{}),...(email.trim()?{login_hint:email.trim()}:{})},"Google 창에서 채널 연결을 완료하세요.");}}><Play size={16}/>{busy?"처리 중…":accountId?"Google로 다시 연결":"Google로 채널 연결"}</button>
    </>}
    {showForm && identifiedChannels.length > 0 && <button disabled={busy} onClick={()=>openForm(null)}>취소</button>}
    {state && (managed !== null || error || state.pending) && refreshButton}
    {message&&<p role="status">{message}</p>}{error&&<p role="alert">{error}</p>}
  </Panel>;
}

