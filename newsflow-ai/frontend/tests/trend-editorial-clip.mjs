import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createEditorialRecovery } from '../src/studio/core/editorialRecovery.js';

const review = createEditorialRecovery({
  useState: x => [x, () => {}],
  createElement: (type, props, ...children) => ({type,props,children}),
});
const href = '/api/trend/runs/abcd/remaining-scenes?inspect_clip=true';
function panel(url) {
  return review({csrfToken:'test',run:{id:'abcd',revision:1,limit:'20',
    retake:{position:1,detail:'마지막 동작을 확인하세요.',review_url:url}}});
}
test('offer the current scene review separately from a paid rerender', () => {
  const el = panel(href);
  const link = el.children.find(x => x?.type === 'a');
  assert.equal(link.props.href,href);
  assert.deepEqual(link.children,['영상 확인']);
  assert.equal(link.props.onClick,undefined);
  assert.ok(el.children.some(x => x?.type === 'button'));
});
test('suppress missing, foreign or executable review destinations', () => {
  for (const invalid of [undefined,'https://example.org/', 'javascript:void(0)', href.replace('abcd','ffff')]) {
    assert.ok(!panel(invalid).children.some(x => x?.type === 'a'));
  }
});
