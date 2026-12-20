export function approveNewsScript() {
  return window.confirm("선택한 기사 원문으로 유료 대본 생성과 검증을 진행할까요? 영상 제작 전에는 장면 견적을 다시 보여드립니다.");
}

export function approveNewsVideo(model: string, estimate: {total: string; currency: string; scenes: unknown[]}, voice: string) {
  const amount = Number(estimate.total);
  if (estimate.currency !== "USD" || !Number.isFinite(amount) || amount <= 0 || !estimate.scenes?.length)
    throw Error("장면 수와 USD 견적을 확인할 수 없습니다. 견적을 다시 확인해 주세요.");
  const audio = voice === "elevenlabs" ? "\n기존 음성이 없으면 ElevenLabs 음성 비용이 별도로 발생할 수 있습니다." : "";
  return window.confirm(model + " · " + estimate.scenes.length + "장면\nHiggsfield 예상 비용 US$" + estimate.total + audio + "\n승인하면 장면을 생성하고 자막과 함께 합성합니다. 진행할까요?");
}
