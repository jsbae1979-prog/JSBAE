export function nfTrendChoice(latest: {id:string; schedule_id:string; status:string}|undefined, stored:string, dismissed:string|null):string;
export function nfTrendSceneLabel(run: {status:string; progress?:{sceneCount?:number; estimatedSeconds?:number; completedScenes?:number; currentScene?:number; sceneState?:string}}|undefined):string;
