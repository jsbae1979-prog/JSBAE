export function createEditorialRecovery(React) {
  const h = React.createElement;
  return function EditorialRecovery({run,csrfToken}) {
    const [busy, setBusy] = React.useState(false);
    const [message, setMessage] = React.useState('');
    async function resumeSaved() {
      if (busy) return;
      setBusy(true);
      try {
        const response = await fetch('/schedules/runs/'+run.id+'/retry', {method:'POST', credentials:'same-origin',
          body:new URLSearchParams({revision:String(run.revision),csrf_token:csrfToken,consent:'true',[run.retake?'retake':run.layout?'layout':'reuse_draft']:'true'}),
          headers:{Accept:'application/json'}});
        const data = await response.json();
        if (!response.ok || !data.resumed) throw new Error(data.detail || '재개 결과를 확인하세요.');
        window.location.reload();
      } catch (error) { setMessage(error.message); setBusy(false); }
    }
    async function submit(event) {
      event.preventDefault();
      if (busy) return;
      const body = new URLSearchParams(new FormData(event.currentTarget));
      body.set('csrf_token', csrfToken);
      body.set('revision', String(run.revision));
      setBusy(true);
      try {
        const response = await fetch('/schedules/runs/' + run.id + '/retry', {
          method: 'POST', credentials: 'same-origin', headers: {Accept:'application/json'}, body
        });
        const result = await response.json();
        if (!response.ok || !result.resumed) throw new Error(result.detail || '재개 결과를 확인하세요.');
        window.location.reload();
      } catch (error) {
        setMessage(error.message);
        setBusy(false);
      }
    }
    if (run.retake) return h('div',{className:'trend-review'},h('p',null,run.retake.detail),
      run.retake.review_url === '/api/trend/runs/'+encodeURIComponent(run.id)+'/remaining-scenes?inspect_clip=true'
        && h('a',{href:run.retake.review_url,className:'trend-reserve'},'영상 확인'),
      h('button',{type:'button',onClick:resumeSaved,disabled:busy},run.retake.position+'번 장면 교정 · 기존 US$ '+run.limit+' 이내'),h('p',{role:'status'},message));
    if (run.layout) return h('div', {className:'trend-review'},
      h('p',null,run.layout.observation),
      h('button',{type:'button',onClick:resumeSaved,disabled:busy},'첫 이미지 배치로 재검사 · 총 US$ '+run.limit+' 이내'),
      h('p',{role:'status'},message));
    if (run.landmark) return h('form',{className:'trend-review',onSubmit:submit},
      h('input',{type:'hidden',name:'layout',value:'true'}),h('input',{type:'hidden',name:'consent',value:'true'}),
      h('label',null,'첫 이미지에서 확인한 위치',h('input',{name:'note',required:true,maxLength:140})),
      h('label',null,'촬영 지시 수정 · 원래 표현 => 새 표현',h('textarea',{name:'edits',required:true,maxLength:1000})),
      h('button',{disabled:busy},'수정한 동선 재검사 · 기존 US$ '+run.limit+' 이내'),h('p',{role:'status'},message));
    return h('details', {className:'trend-review'}, h('summary',null,'저장 대본으로 계속 · 주제 수정'),
      run.can_reuse && h('button',{type:'button',onClick:resumeSaved,disabled:busy},'저장된 대본으로 계속 · 기존 US$ '+run.limit+' 이내'),
      h('form',{onSubmit:submit},h('label',null,'이번 이야기',h('textarea',{name:'premise',required:true,minLength:3,maxLength:250})),
        h('label',null,'유지할 등장인물·동물 종류 (쉼표로 구분)',h('input',{name:'cast_terms',required:true,maxLength:185})),
        h('label',null,h('input',{type:'checkbox',name:'consent',value:'true',required:true}),
          ' 앞선 비용을 포함해 총 US$ '+run.limit+' 안에서 제작'),
        h('button',{type:'submit',disabled:busy},'이 주제로 제작 재개'),h('p',{role:'status'},message)));
  };
}
