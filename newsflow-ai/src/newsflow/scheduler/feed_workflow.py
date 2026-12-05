"""Bridge scheduled image stages to the existing TOP-3 batch service.

This bridge is not an authorization grant. Production callers must inject a
scoped step callable and a trusted quote resolver; neither credentials nor a
provider fallback is implemented here.
"""
from copy import deepcopy

from .content_workflow import WorkflowError


def stored_quote_bound(feeds, row, rank):
    """Read the existing server-bound per-image quote; never trust form prices."""
    item = next((i for i in row.result['items'] if i.get('rank') == rank), None)
    if not item:
        raise WorkflowError('이미지 견적 범위를 확인하세요.')
    quote = feeds.costs.quote(row)
    matches = [b for b in quote.get('bounds', [])
               if b.get('rank') == rank and b.get('attempt') == item.get('attempt')]
    if len(matches) != 1:
        raise WorkflowError('이미지 견적 범위를 확인하세요.')
    return matches[0]['maximumUsd']


class FeedStages:
    def __init__(self, feeds, selection, *, quote_max, run_step):
        self.feeds = feeds
        self.selection = deepcopy(selection)
        self.quote_max = quote_max
        self.run_step = run_step

    @staticmethod
    def _analysis(context):
        value = context.get('artifacts', {}).get('analyze', {}).get('analysis_id')
        if type(value) is not int or value <= 0:
            raise WorkflowError('완료된 TOP 3 분석을 확인하세요.')
        return value

    def _batch(self, context):
        identifier = context.get('artifacts', {}).get('prepare_images', {}).get('batch_id')
        if type(identifier) is not int or identifier <= 0:
            raise WorkflowError('이미지 제작 기록을 확인하세요.')
        row = self.feeds.get(identifier)
        if row.evidence.get('analysis_id') != self._analysis(context):
            raise WorkflowError('이미지와 분석 출처가 다릅니다.')
        return row

    def prepare(self, context):
        identifier = self.feeds.create(self._analysis(context), self.selection, feed_style='ai_design_v1')
        return {'batch_id': identifier}

    def quote(self, stage, context):
        rank = self._rank(stage)
        row = self._batch(context)
        self._pending(row, rank)
        return self.quote_max(row, rank)

    def generate(self, stage, context, request_id):
        rank = self._rank(stage)
        row = self._batch(context)
        self._pending(row, rank)
        self.run_step(row.id, request_id)
        updated = self.feeds.get(row.id)
        item = next(i for i in updated.result['items'] if i['rank'] == rank)
        if item.get('status') != 'success' or not item.get('generation_id'):
            raise WorkflowError('이미지 생성 결과를 확인하세요.')
        return {'batch_id': row.id, 'rank': rank, 'generation_id': item['generation_id']}

    @staticmethod
    def _rank(stage):
        if stage not in {'image_1', 'image_2', 'image_3'}:
            raise WorkflowError('이미지 단계를 확인하세요.')
        return int(stage[-1])

    @staticmethod
    def _pending(row, rank):
        items = row.result['items']
        if any(i.get('status') in {'unknown', 'running', 'failed'} for i in items):
            raise WorkflowError('이전 이미지 결과를 확인하세요.')
        pending = next((i for i in items if i.get('status') == 'pending'), None)
        if not pending or pending.get('rank') != rank:
            raise WorkflowError('생성 대기 중인 이미지 순서를 확인하세요.')
