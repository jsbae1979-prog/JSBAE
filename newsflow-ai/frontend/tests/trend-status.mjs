import { test } from 'node:test';
import assert from 'node:assert/strict';
import { nfTrendChoice, nfTrendSceneLabel } from '../src/studio/core/trendStatus.js';

const run = { id:'run-b', schedule_id:'schedule-b', status:'interrupted' };
test('use the current run for a fresh session, stale schedule and a legacy unbound new-draft marker', () => {
  for (const saved of ['', 'previous-schedule', '__new__']) {
    assert.equal(nfTrendChoice(run, saved, null), run.schedule_id);
  }
});
test('an explicitly dismissed run stays dismissed without masking another run', () => {
  assert.equal(nfTrendChoice(run, '__new__', run.id), '');
  assert.equal(nfTrendChoice(run, '__new__', 'other-run'), run.schedule_id);
  assert.equal(nfTrendChoice(undefined, '', null), '');
  assert.equal(nfTrendChoice(undefined, 'stored', null), 'stored');
});
test('distinguish 0/5 observations from missing counts and acknowledge interruption', () => {
  assert.equal(nfTrendSceneLabel({...run,progress:{sceneCount:5,completedScenes:0,currentScene:1,estimatedSeconds:45}}),
    '장면 0/5개 완료 · 예상 45초 · 1번 장면 중단');
  assert.equal(nfTrendSceneLabel({...run,progress:{sceneCount:5}}),'총 5장면');
});
