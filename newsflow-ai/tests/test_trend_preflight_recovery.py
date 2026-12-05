"""A refusal before dispatch can be retried once. An uncertain send keeps its hold."""
import unittest
from uuid import uuid4
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from newsflow.db.models import AppSetting, APIRequestReservation, ProductionSchedule, ScheduledRun, utcnow
from newsflow.scheduler.content_workflow import AuthoringNotSent, ContentWorkflow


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
