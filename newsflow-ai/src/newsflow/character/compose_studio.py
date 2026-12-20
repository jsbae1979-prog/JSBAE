"""Join reviewed clips locally, preserving selected audio and Image Studio lettering."""
from .compose import digest, run
from .kling import validate, dimensions
from .schema import CharacterError
from newsflow.video.ai.clips import probe_clip, FORMAT_WHITELIST
from newsflow.video.engine import FFmpegAdapter

def music_fade_filter(seconds):
    duration = min(1.5, seconds / 4)
    return f'afade=t=out:st={seconds-duration:g}:d={duration:g}:curve=hsin'


def compose_studio(folder, story, clips, *, settings, ffmpeg=None, ffprobe=None, precise=False,
                   fade_music=False, image_reference=None, protect_caption=False, image_caption=None):
    if getattr(story, 'schema_version', None) == 3:
        from .editing import compose_episode
        return compose_episode(folder, story, clips, settings=settings, ffmpeg=ffmpeg, ffprobe=ffprobe,
                               **({'precise': True} if precise else {}))
    settings=validate(settings)
    total=sum(s.seconds for s in story.scenes)
    if total!=settings['duration']: raise CharacterError('media')
    if len(clips)==1:
        from .kling import as_generation
        from newsflow.video_models.catalog import validate as validate_generation
        if validate_generation(as_generation(settings,total)):raise CharacterError('media')
        clip_durations=[total]
    elif len(clips)==len(story.scenes):
        clip_durations=[scene.seconds for scene in story.scenes]
    else:
        raise CharacterError('media')
    binary=str(FFmpegAdapter.executable('ffmpeg',ffmpeg))
    work=folder/'compose'
    work.mkdir(exist_ok=False)
    width,height=dimensions(settings)
    normalized=[]
    protection=[]
    caption_added=False
    for i,(clip,seconds) in enumerate(zip(clips,clip_durations)):
        info=probe_clip(clip,ffprobe)
        if info['duration']<seconds-2 or (settings['sound']=='on' and not info['has_audio']):
            raise CharacterError('media')  # Never replace a requested voice with fabricated silence.
        target=work/f'scene-{i}.mp4'
        reveal = ''
        lettering = ''
        card = None
        if protect_caption and image_caption != '':
            from .image_caption import samples, fading_caption, restore_filter, caption_start, caption_card, fixed_artwork
            frames = samples(binary, clip, seconds) if info['width'] * height == info['height'] * width else []
            region = fading_caption(frames)
            record = {'clip': i+1, 'sampled': bool(frames), 'restored': region}
            if region:
                artwork = work/f'artwork-{i}.png'
                placement = fixed_artwork(binary, clip, region, seconds, width, height, artwork)
                if placement:
                    x, y, start = placement
                    card = artwork
                    record.update(text_source='original_ink', first_frame=start, x=x, y=y)
                else:
                    lettering = restore_filter(region, width, height, seconds)
            if image_caption and not region:
                start = caption_start(frames, image_caption, work, seconds)
                if start is None:
                    record['text_source'] = 'visible'
                else:
                    if start == 0 and info['width'] * height == info['height'] * width:
                        from .image_caption import lettering_transition
                        start = lettering_transition(binary, clip, seconds)
                    card = work/f'caption-{i}.png'
                    x,y = caption_card(image_caption, width, height, frames, card)
                    caption_added=True
                    record.update(text_source='image_draft', first_frame=start, x=x, y=y)
            protection.append(record)
        if image_reference:
            from .image_direction import reveal_filter
            reveal = reveal_filter(image_reference, width, height, i == 0,
                                   source=(binary, clip, seconds) if protect_caption else None)
        args=[binary,'-nostdin','-n','-v','error','-protocol_whitelist','file',
              '-format_whitelist',FORMAT_WHITELIST,'-i',str(clip.resolve())]
        graph=(f'scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,'
              'setsar=1,fps=30,format=yuv420p,'
              f'tpad=stop_mode=clone:stop_duration={max(0,seconds-info["duration"]):.3f}' + lettering + reveal)
        if card:
            args+=['-protocol_whitelist','file','-i',str(card.resolve()),'-filter_complex',
                   f"[0:v]{graph}[picture];[picture][1:v]overlay={x}:{y}:eof_action=repeat:enable='gte(n,{start})'[captioned]",
                   '-map','[captioned]']
            if settings['sound']=='on':
                args+=['-map','0:a:0']
        else:
            args+=['-vf',graph]
        args+=['-t',str(seconds),'-c:v','libx264','-preset','ultrafast','-crf','22','-threads','2']
        if settings['sound']=='on':
            audio_filter = f'apad,atrim=duration={seconds},asetpts=PTS-STARTPTS'
            if fade_music and i == len(clips) - 1:
                audio_filter += ',' + music_fade_filter(seconds)
            args+=['-af',audio_filter,
                   '-c:a','aac','-ar','48000','-ac','2']
        else:
            args+=['-an']
        run(args+[str(target.resolve())],work)
        if card:
            from .image_caption import check_overlay_tail
            scores = check_overlay_tail(binary, target, seconds, card, width, height, x, y)
            record['tail_ink_match'] = scores
            if scores and min(scores) < .75:
                record['review_needed'] = True
        normalized.append(target)
    # Code-owned list entries only. No uploaded filename reaches this demuxer.
    (work/'clips.txt').write_text(''.join(f"file 'scene-{i}.mp4'\n" for i in range(len(clips))),encoding='ascii')
    joined=work/'joined.mp4'
    run([binary,'-nostdin','-n','-v','error','-f','concat','-safe','1',
         '-protocol_whitelist','file','-i','clips.txt','-c','copy',str(joined.resolve())],work)
    # Normalized clips contain only reviewed video and, when selected, their original
    # model audio. Remux the joined streams without subtitles, labels, TTS or SFX.
    # This does not remove text/audio already present inside a supplier's clip.
    output=folder/'final.mp4'
    args=[binary,'-nostdin','-n','-v','error','-protocol_whitelist','file','-i',str(joined.resolve()),
          '-map','0:v:0','-t',str(total),'-c:v','copy']
    args+=['-map','0:a:0','-c:a','copy'] if settings['sound']=='on' else ['-an']
    run(args+['-movflags','+faststart',str(output.resolve())],work)
    info=probe_clip(output,ffprobe)
    if ((info['width'],info['height'])!=(width,height) or abs(info['duration']-total)>.1
            or info['has_audio']!=(settings['sound']=='on')): raise CharacterError('media')
    run([binary,'-nostdin','-v','error','-protocol_whitelist','file','-i',str(output.resolve()),'-f','null','-'],work)
    return {'file':'final.mp4','sha256':digest(output),'media':info,'sound':settings['sound'],
            'audio_source':'model_output' if settings['sound']=='on' else 'none',
            'native_resolution':'not_verified','output_quality':settings['output_quality'],
            **({'caption_protection':protection} if protect_caption else {}),
            'captions_added':caption_added,'voice_added':False,'ai_label_burned_in':False,
            'human_quality':'NOT VERIFIED'}
