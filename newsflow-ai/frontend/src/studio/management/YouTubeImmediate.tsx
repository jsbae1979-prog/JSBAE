import { useCoverName, useYouTubeReceipt } from "../VideoCovers";
import { useRef, useState } from "react";
import type { Item } from "../contracts";

export default function YouTubeImmediate({project, form, channel, csrf}: {
  project: Item; form: Item; channel?: Item; csrf: string;
}) {
  const [privacy, setPrivacy] = useState("private"), [audience, setAudience] = useState("");
  const [showAI, setShowAI] = useState(false);
  const [approved, setApproved] = useState(""), [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(""), [receipt, setReceipt] = useState("");
  const lock = useRef(false);
  const title = String(form.title ?? project.title ?? ""), description = String(form.description ?? "");
  const hashtags = String(form.hashtags ?? "");
  const cover=useCoverName(project);
  const follow=useYouTubeReceipt(project.mediaUrl, setMessage);
  const selection = JSON.stringify([project.id,cover, title, description, hashtags, channel?.id, privacy, audience, showAI]);
  async function post(path: string, fields: Record<string,string>) {
    const r = await fetch(path, {method:"POST", headers:{Accept:"application/json"}, body:new URLSearchParams({...fields, csrf_token:csrf})});
    const data = await r.json();
    if (!r.ok) throw Error(typeof data.detail === "string" ? data.detail : "게시 입력 항목을 확인하세요.");
    return data;
  }
  async function submit() {
    if (lock.current || !channel || !audience || approved !== selection) return;
    lock.current = true; setBusy(true); setMessage("영상과 채널을 확인하고 있습니다.");
    try {
      const check = await post("/publishing/unified/review", {render_job_id:String(project.id).split(":")[1],
        target:"youtube", youtube_account:String(channel.id), title, description, hashtags,
        youtube_category_id:"22", ai_disclosure:showAI?"disclose":"not_required", content_reviewed:"true", copyright_confirmed:"true", sources_confirmed:"true"});
      if (!check.can_execute) {
        setMessage(check.message || "이 영상의 기존 게시 결과를 확인하세요."); return;
      }
      setMessage("YouTube에 업로드 중입니다.");
      const result = await post("/publishing/unified/"+check.id+"/execute", {approval_token:check.approval_token,
        consent:"true", privacy, made_for_kids:audience, youtube_public_consent:String(privacy !== "private")});
      setMessage(result.message || "게시 기록을 확인하세요.");
      if (result.status === "complete") { setReceipt(selection); if(result.message?.includes(" · 표지 ")) follow(check.id); window.dispatchEvent(new Event("newsflow:publication-update")); }
    } catch (error) { setMessage(error instanceof Error ? error.message : "게시 결과를 확인하세요."); }
    finally { setBusy(false); setApproved(""); lock.current = false; }
  }
  if (!channel) return null;
  return <fieldset disabled={busy} className="mg-form"><legend>YouTube Shorts 바로 게시</legend>
    <label>공개 범위<select value={privacy} onChange={e=>setPrivacy(e.target.value)}><option value="private">비공개</option><option value="unlisted">일부 공개</option><option value="public">공개</option></select></label>
    <label>아동용 영상인가요?<select value={audience} onChange={e=>setAudience(e.target.value)}><option value="">선택하세요</option><option value="no">아니요</option><option value="yes">예</option></select></label>
    <label><input type="checkbox" checked={showAI} onChange={e=>setShowAI(e.target.checked)}/>YouTube에 AI 생성 표시</label>
    <label><input type="checkbox" checked={approved===selection} onChange={e=>setApproved(e.target.checked?selection:"")}/>영상·문구·출처·권리를 확인했으며 선택한 공개 범위로 게시합니다.</label>
    <button type="button" className="mg-primary" disabled={!channel || !audience || approved!==selection || receipt===selection} onClick={()=>void submit()}>{busy?"게시 처리 중…":"바로 게시"}</button>
    {message && <small role="status">{message}</small>}
  </fieldset>;
}
