import { useState } from "react";
import PlatformCard from "./PlatformCard";
import type { Item } from "../contracts";

const imagePlatforms = [
  ["instagram", "Instagram 피드"], ["youtube", "YouTube Shorts"],
  ["tiktok", "TikTok"], ["facebook", "Facebook 페이지"],
];

export default function ImagePlatforms({ accounts, busy, targets, select }: {
  accounts: Item[]; busy: boolean; targets: string[]; select: (targets: string[]) => void;
}) {
  const [platform, setPlatform] = useState("");
  function available(id: string) {
    return accounts.filter(account => id === "instagram" ? account.instagramReady : id === "facebook" && account.facebookReady);
  }
  function name(account: Item, id: string) {
    return id === "instagram" && account.instagramName ? "@" + account.instagramName : account.label;
  }
  const choices = available(platform);
  return <>
    <div className="mg-publish-platforms">
      {imagePlatforms.map(([id, label]) => {
        const supported = id === "instagram" || id === "facebook";
        const linked = available(id);
        const status = !supported ? "이미지 게시 미지원" : !linked.length ? "계정 연결 필요" :
          "연결됨 · " + linked.map(account => name(account, id)).join(", ");
        return <PlatformCard key={id} platform={id} label={label} status={status}
          type="radio" name="image-publish-platform" aria-label={label + " 게시 대상"}
          disabled={busy || !supported} checked={platform === id}
          onChange={() => {setPlatform(id);select(linked.length === 1 ? [linked[0].id + ":" + id] : []);}}
          settings={supported && <button type="button" className="mg-button" style={{marginLeft:"auto",fontSize:11,padding:"3px 7px",minHeight:24}} aria-label={label + " 계정 설정"}
            onClick={() => {
              history.pushState({}, "", "/studio/settings?tab=accounts&platform=" + id);
              window.dispatchEvent(new PopStateEvent("popstate"));
              window.scrollTo({top:0});
            }}>계정 설정</button>} />;
      })}
    </div>
    {choices.length > 1 && <label>게시 계정<select disabled={busy} value={targets[0] ?? ""} onChange={e=>select(e.target.value ? [e.target.value] : [])}>
      <option value="">계정 선택</option>
      {choices.map(account=><option key={account.id} value={account.id + ":" + platform}>{name(account,platform)}</option>)}
    </select></label>}
  </>;
}
