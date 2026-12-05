"""Advance an image-first short one durable scene step at a time.

The caller supplies already-scoped existing studio and video operations. This
does not create credentials or publish, and never retries a submitted request.
"""
from pathlib import Path
from .scene_video import prepare_scene, submit_scene, observe_scene


class SceneSequence:
    def __init__(self, *, images, image_journal, video_journal, studio, model, video_client,
                 upload_scoped, quote_scoped, submit_scoped, check_scoped, fetch_scoped,
                 output_dir, ffmpeg=None, ffprobe=None):
        self.images, self.image_journal, self.video_journal = images, image_journal, video_journal
        self.studio, self.model, self.video_client = studio, model, video_client
        self.upload, self.quote, self.submit = upload_scoped, quote_scoped, submit_scoped
        self.check, self.fetch = check_scoped, fetch_scoped
        self.output_dir, self.ffmpeg, self.ffprobe = output_dir, ffmpeg, ffprobe

    def advance(self, identifier, plan, *, image_selection, authorized):
        if authorized is not True:
            raise ValueError('자동 제작 설정을 확인하세요.')
        images = self.image_journal.verify_plan(identifier, plan, image_selection)['scenes']
        previous, clips = None, []
        for position, direction in enumerate(plan['scenes']):
            state = self.video_journal.read_scene(identifier, plan, position, model=self.model['id'])
            if state['state'] == 'downloaded':
                previous = observe_scene(self.video_journal, identifier, plan, position,
                    model=self.model['id'], output_dir=self.output_dir, check_scoped=self.check,
                    fetch_scoped=self.fetch, ffprobe=self.ffprobe)
                clips.append(previous)
                continue
            if state['state'] == 'submitted':
                return observe_scene(self.video_journal, identifier, plan, position,
                    model=self.model['id'], output_dir=self.output_dir, check_scoped=self.check,
                    fetch_scoped=self.fetch, ffprobe=self.ffprobe)
            if state['state'] not in {'pending', 'quoted'}:
                raise ValueError('이전 영상 요청의 견적 또는 결과를 확인하세요. 자동 재전송하지 않습니다.')
            image = images[position]
            if direction['image_role'] in {'start', 'destination'} and image['state'] == 'pending':
                self.images.generate(identifier, plan, position, selection=image_selection, authorized=True)
                return {'state': 'image_ready', 'position': position}
            if direction['image_role'] in {'start', 'destination'} and image['state'] != 'success':
                raise ValueError('장면 이미지 요청의 결과를 확인하세요.')
            image_receipt = image if direction['image_role'] in {'start', 'destination'} else None
            parent = previous if direction['connection'] == 'continue' else None
            frame_dir = Path(self.output_dir)
            if parent is not None:
                if frame_dir.is_symlink() or frame_dir.is_junction() or not frame_dir.is_dir():
                    raise ValueError('장면 프레임 저장 위치를 확인하세요.')
                frame_dir = frame_dir / f'frames-{identifier}-{position:03}'
                if frame_dir.is_symlink() or frame_dir.is_junction():
                    raise ValueError('장면 프레임 저장 위치를 확인하세요.')
                frame_dir.mkdir(exist_ok=True)
            prepared = prepare_scene(plan, position, model=self.model, client=self.video_client,
                studio=self.studio, upload_scoped=self.upload, image_receipt=image_receipt,
                previous_clip=parent, output_dir=frame_dir, frame_receipt=state.get('frame_receipt'),
                on_frame=lambda clip, frame: self.video_journal.record_frame(identifier, plan, position,
                    model=self.model['id'], clip_sha256=clip, frame_sha256=frame), ffmpeg=self.ffmpeg)
            price = self.quote(prepared['payload'])
            self.video_journal.quote(identifier, plan, position, model=self.model['id'],
                                     payload=prepared['payload'], quote_usd=price)
            submit_scene(self.video_journal, identifier, plan, position, model=self.model['id'],
                         payload=prepared['payload'], submit_scoped=self.submit)
            return {'state': 'submitted', 'position': position}
        return {'state': 'scenes_complete', 'count': len(plan['scenes']), 'clips': clips}
