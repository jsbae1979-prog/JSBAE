"""A refusal before dispatch can be retried once. An uncertain send keeps its hold."""
import unittest
from uuid import uuid4
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from newsflow.db.models import AppSetting, APIRequestReservation, ProductionSchedule, ScheduledRun, utcnow
from newsflow.scheduler.content_workflow import AuthoringNotSent, ContentWorkflow, authoring_request_id


class AuthoringRecoveryTest(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://')
        for model in (AppSetting, APIRequestReservation, ProductionSchedule, ScheduledRun):
            model.__table__.create(engine)
        self.sessions = sessionmaker(engine)
        self.run = uuid4().hex
        self.calls = 0
        self.fail = AuthoringNotSent('unresolved_requests')
        self.workflow = ContentWorkflow(self.sessions, self)
        with self.sessions.begin() as session:
            session.add(ScheduledRun(id=self.run, job_id=uuid4().hex, schedule_id=uuid4().hex,
                scheduled_for=utcnow(), status='running', message='', options={'content_workflow':{
                    'version':1, 'mode':'trend_shorts', 'stage':1, 'state':'ready', 'reference_analysis_enabled':True,
                    'artifacts':{}, 'limit':'20', 'reserved':'1'}}))
        self.addCleanup(engine.dispose)

    def quote(self, stage, context):
        return '2'

    def execute(self, stage, context, request):
        self.calls += 1
        if self.fail:
            raise self.fail
        return {'analysis':'result'}

    def test_wait_checks_journal_then_runs_only_current_stage(self):
        self.assertEqual(self.workflow.advance(self.run),'waiting_author')
        self.assertEqual(self.workflow._read(self.run)['reserved'],'1')
        with self.sessions.begin() as session:
            session.add(APIRequestReservation(id='prior',request_id='prior',kind='script',model='model',
                provider='claude_api',status='reserved',reserved_usd='1',bounds={},prices={}))
        with patch('newsflow.scheduler.content_workflow.validate_authorization', return_value={'analysis_provider':'claude_api'}):
            self.assertEqual(self.workflow.advance(self.run),'waiting_author')
            self.assertEqual(self.calls,1)
            with self.sessions.begin() as session:
                session.get(APIRequestReservation,'prior').status='success'
            self.fail=None
            self.assertEqual(self.workflow.advance(self.run),'ready')
        self.assertEqual(self.calls,2)
        self.assertEqual(self.workflow._read(self.run)['stage'],2)

    def test_uncertain_exception_keeps_original_charge_and_never_repeats(self):
        self.fail=TimeoutError()
        self.assertEqual(self.workflow.advance(self.run),'unknown')
        self.assertEqual(self.workflow.advance(self.run),'unknown')
        self.assertEqual(self.workflow._read(self.run)['reserved'],'3')
        self.assertEqual(self.calls,1)

    def test_authentication_error_is_not_a_retry(self):
        self.fail=AuthoringNotSent('authentication_required')
        self.assertEqual(self.workflow.advance(self.run),'authoring_not_sent')
        self.assertEqual(self.workflow._read(self.run)['reserved'],'1')
        self.assertEqual(self.calls,1)

    def test_completed_other_production_does_not_consume_this_productions_limit(self):
        old_run = uuid4().hex
        prior = authoring_request_id(old_run, 'timed_review')
        with self.sessions.begin() as session:
            session.add(ScheduledRun(id=old_run, job_id=uuid4().hex, schedule_id=uuid4().hex,
                scheduled_for=utcnow(), status='completed', message='', options={'content_workflow':{
                    'mode':'trend_shorts','state':'completed'}}))
            session.add(APIRequestReservation(id='prior',request_id=prior,kind='script',model='model',
                provider='claude_api',status='unknown',finished_at=utcnow(),reserved_usd='0.237',bounds={},prices={}))
        self.assertEqual(self.workflow.advance(self.run), 'waiting_author')
        self.fail = None
        with patch('newsflow.scheduler.content_workflow.validate_authorization', return_value={'analysis_provider':'claude_api'}):
            self.assertEqual(self.workflow.advance(self.run), 'ready')
        self.assertEqual(self.workflow._read(self.run)['reserved'], '3')
        with self.sessions() as session:
            receipt = session.get(APIRequestReservation, 'prior')
            self.assertEqual((receipt.status, receipt.reserved_usd), ('unknown','0.237'))
            self.assertIsNone(session.get(AppSetting, 'trend.prior:' + self.run))

    def test_unknown_with_no_proven_other_owner_does_not_poll_or_resend(self):
        self.assertEqual(self.workflow.advance(self.run), 'waiting_author')
        with self.sessions.begin() as session:
            session.add(APIRequestReservation(id='own',request_id=authoring_request_id(self.run,'timed_review'),
                kind='script',model='model',provider='claude_api',status='unknown',finished_at=utcnow(),
                reserved_usd='1',bounds={},prices={}))
        with patch('newsflow.scheduler.content_workflow.validate_authorization', return_value={'analysis_provider':'claude_api'}):
            self.assertEqual(self.workflow.advance(self.run),'author_receipt_unresolved')
        self.assertEqual(self.calls,1)
