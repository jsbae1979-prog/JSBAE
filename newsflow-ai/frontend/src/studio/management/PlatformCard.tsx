import type { ReactNode } from "react";
import { PlatformIcon } from "./shared";

export default function PlatformCard({ platform, label, status, settings, ...input }: {
  platform: string; label: string; status: string; settings?: ReactNode;
  type: "radio" | "checkbox"; name?: string; checked: boolean; disabled?: boolean;
  "aria-label": string; onChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
}) {
  return <article className="publish-choice">
    <label className="publish-choice-option">
      <PlatformIcon id={platform} /><strong>{label}</strong><input {...input} />
    </label>
    <div className="publish-choice-meta">
      <span title={status}>{status}</span>{settings}
    </div>
  </article>;
}
