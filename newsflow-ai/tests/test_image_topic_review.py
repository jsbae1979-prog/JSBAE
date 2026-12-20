import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from newsflow.db.models import APIRequestReservation, utcnow
from newsflow.gui.creation_routes import ImageTopic, suggest_image_topic
from newsflow.intelligence.api_settings import image_topic_consent


class TopicReviewTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://')
        APIRequestReservation.__table__.create(self.engine)
        self.sessions = sessionmaker(self.engine)
        self.calls = []
        self.id = uuid4().hex
        self.settings = SimpleNamespace(provider='claude_api', model='claude-sonnet-4-6', input_price_per_1m=Decimal(3),
            output_price_per_1m=Decimal(15), search_price_per_1k=Decimal(10), request_limit_usd=Decimal(1))
        self.request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            sessions=self.sessions,character_authoring=SimpleNamespace(generate=self.generate))))
        self.addCleanup(self.engine.dispose)

    def generate(self, *args, **kwargs):
        self.calls.append((kwargs['request_id'],image_topic_consent.get()))
        return ImageTopic(topic='새벽 시장의 고양이가 떨어진 귤을 앞발로 굴린다.',caption='굴러온 아침')

    def click(self, token=''):
        with patch('newsflow.intelligence.api_settings.read_api_settings',return_value=self.settings):
            return suggest_image_topic(self.request, self.id, True, token)

    def test_ready_topic_uses_one_claude_call(self):
        response=self.click()
        self.assertIn('고양이',response['topic'])
        self.assertEqual(response['caption'],'굴러온 아침')
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.calls[0][1],None)

    def test_review_is_bound_to_record_and_request(self):
        with self.sessions.begin() as session:
            session.add(APIRequestReservation(id='past',request_id=uuid4().hex,provider='claude_api',kind='script',
                model=self.settings.model,status='unknown',reserved_usd='0.237000',bounds={},prices={},finished_at=utcnow()))
        response=self.click()
        self.assertEqual(response.status_code,409)
        token=json.loads(response.body)['review_token']
        self.assertEqual(self.calls,[])
        self.id=uuid4().hex
        changed=self.click(token)
        self.assertEqual(changed.status_code,409)
        token=json.loads(changed.body)['review_token']
        self.assertIn('고양이',self.click(token)['topic'])
        self.assertEqual(self.calls,[('image-topic:'+self.id,('image-topic:'+self.id,token))])
        self.assertIsNone(image_topic_consent.get())
