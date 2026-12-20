import { useEffect, useState } from "react";
import type { Item } from "../contracts";

export function useNewsShortsRun(draftId: number | undefined) {
  const [data, setData] = useState<Item | null>(null);
  useEffect(() => {
    if (!draftId) return;
    const controller = new AbortController();
    let timer = 0;
    let inFlight = false;
    async function refresh() {
      if (inFlight || controller.signal.aborted) return;
      window.clearTimeout(timer);
      if (document.hidden) return;
      inFlight = true;
      let delay = 4000;
      try {
        const response = await fetch("/api/studio/production-context?shorts_draft_id=" + draftId,
          {credentials:"same-origin", cache:"no-store", signal:controller.signal});
        if (!response.ok) throw Error("status");
        const next = await response.json();
        if (next.draftId === draftId && !controller.signal.aborted) {
          setData(next);
          if (next.plan || next.render?.status === "running") delay = next.mediaUrl ? 4000 : 2000;
        }
      } catch {
        if (!controller.signal.aborted) setData(previous => ({...(previous?.draftId === draftId ? previous : {}), draftId, delayed:true}));
      } finally {
        inFlight = false;
        if (!controller.signal.aborted && !document.hidden) timer = window.setTimeout(refresh, delay);
      }
    }
    void refresh();
    document.addEventListener("visibilitychange",refresh);
    window.addEventListener("focus",refresh);
    window.addEventListener("news-shorts-changed",refresh);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange",refresh);
      window.removeEventListener("focus",refresh);
      window.removeEventListener("news-shorts-changed",refresh);
    };
  }, [draftId]);
  return data?.draftId === draftId ? data : null;
}
