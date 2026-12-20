"""Install the image-MP4 worker in the authenticated operating app only."""
import re
from types import SimpleNamespace
from newsflow.meta.routes import services
from newsflow.publishing.image_video_delivery import ImageVideoDelivery
from newsflow.publishing.service import PublishingError
from .youtube_access import _REQUEST

def install(app, owner):
    state=app.state
    def upload(opt,asset):
        # Credential access is scoped to this approved job, channel and verified MP4.
        token=_REQUEST.set(owner)
        try:
            bundle,channel=state.youtube.access_for_upload(int(opt['account']),consent=True)
        finally:
            _REQUEST.reset(token)
        if channel!=opt['identity']:
            raise PublishingError('승인한 YouTube 채널이 변경되었습니다.')
        payload={**opt['copy'],'hashtags':[v.lstrip('#') for v in opt['copy']['hashtags']],
                 'youtube_category_id':'22','ai_disclosure':'disclose','privacy':opt['privacy'],
                 'made_for_kids':opt['audience']=='yes','upload_approved':True,
                 'public_approved':opt['privacy']!='private'}
        return state.unified_publishing.youtube.adapter_factory().upload(asset['path'],payload,bundle,channel,opt['sha'])
    state.image_video_delivery=ImageVideoDelivery(state,lambda: services(SimpleNamespace(app=app)),upload)
    from newsflow.publishing.youtube import GoogleUploadTransport
    from newsflow.publishing.youtube_covers import tick
    def approved_channel(account):
        token = _REQUEST.set(owner)
        try:
            return state.youtube.access_for_upload(account, consent=True)
        finally:
            _REQUEST.reset(token)
    state.image_video_delivery.cover_tick = lambda: tick(state, approved_channel, GoogleUploadTransport(timeout=12))


def wrap(normal,authenticated):
    async def dispatch(scope,receive,send):
        if scope.get('type')=='http':
            method,path=scope.get('method'),scope.get('path','')
            if ((method in ('GET','POST') and path=='/api/studio/image-video-posts') or
                    (method=='POST' and re.fullmatch(r'/api/studio/image-video-posts/[1-9][0-9]*/cancel',path))):
                return await authenticated(scope,receive,send)
        return await normal(scope,receive,send)
    return dispatch

