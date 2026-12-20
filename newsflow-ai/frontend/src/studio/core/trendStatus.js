// Session choice is separate from the server's latest observed manual run.
export function nfTrendChoice(latest, stored, dismissed) {
  if (!latest?.id || !latest.schedule_id) return stored === '__new__' ? '' : stored;
  if (stored === '__new__' && (latest.id === dismissed ||
      (!dismissed && ['completed','cancelled','skipped'].includes(latest.status)))) return '';
  return latest.schedule_id;
}

export function nfTrendSceneLabel(run) {
  const p = run?.progress;
  if (!p || !Number.isInteger(p.sceneCount) || p.sceneCount <= 0) return '';
  const count = Number.isInteger(p.completedScenes) ? p.completedScenes : null;
  let summary = count === null ? '총 ' + p.sceneCount + '장면' : '장면 ' + count + '/' + p.sceneCount + '개 완료';
  if (p.estimatedSeconds > 0) summary += ' · 예상 ' + p.estimatedSeconds + '초';
  if (p.currentScene > 0 && p.currentScene <= p.sceneCount && count !== p.sceneCount) {
    const stopped = ['interrupted','failed','blocked'].includes(run.status);
    const state = {pending:'대기',queued:'접수 대기',submitted:'공급사 접수',submitting:'요청 중',
      generating:'생성 중',in_progress:'생성 중',polling:'상태 확인 중',unknown:'결과 확인 필요',
      downloading:'다운로드 중',ready:'준비',failed:'실패'}[p.sceneState] || '상태 확인 중';
    summary += ' · ' + p.currentScene + '번 장면 ' + (stopped ? '중단' : state);
  }
  return summary;
}
