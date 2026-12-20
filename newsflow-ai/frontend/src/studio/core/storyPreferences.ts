export const genres = {auto:"AI 자동 선택",comedy:"코미디",heartwarming:"감동",daily:"일상",adventure:"모험",action:"액션",fantasy:"판타지",romance:"로맨스",mystery:"미스터리",horror:"공포",healing:"힐링",twist:"반전",lesson:"교훈"} as const;
export type Genre = keyof typeof genres;
export type StoryChoice = {genre:Genre; secondary_genre:Genre|null; dialogue:boolean};
export type Suggestion = StoryChoice & {synopsis:string};

// Manual typing must never dispatch a paid request. For weak genre signals, keep Director auto.
const cues:[Genre,RegExp][]=[
  ["horror",/공포|귀신|비명|유령|무서운|소름|괴담/],
  ["mystery",/미스터리|수수께끼|단서|탐정|범인|추리|의문의/],
  ["comedy",/코미디|웃긴|웃음보|장난|개그|폭소|웃음을 참|몸개그|우스꽝|실수로/],
  ["romance",/로맨스|첫사랑|연인|사랑에 빠|고백|데이트|청혼/],
  ["heartwarming",/감동|재회|그리움|눈물|위로|다시 만나|품에 안|오랜만에|꼭 안아/],
  ["fantasy",/판타지|마법|요정|시간 여행|소원을|초능력|하늘을 나는/],
  ["action",/액션|추격|쫓고 쫓|탈출|질주|구출/],
  ["adventure",/모험|보물|탐험|여정|길을 잃|여행|다리를 건너|따라 달리/],
  ["twist",/반전|알고 보니|뜻밖의 정체/],
  ["healing",/힐링|평온|고요|햇살|산책|잠이 든|잠든|쉬어 가/],
  ["lesson",/교훈|깨닫|배운다|반성|배려/],
  ["daily",/일상|출근|퇴근|회사|사무실|아침|학교|카페/],
];

export function manualSuggestion(text:string):StoryChoice{
  const matches=cues.filter(([,pattern])=>pattern.test(text));
  const silent=/무성극|무언극|무대사|(?:대사|말|대화|목소리|한마디|말 한마디)(?:도|가|이|는)?\s*(?:없|않|하지 않|금지|끔|off|생략)|말없이|침묵|표정만|몸짓만|눈빛만/i;
  const spoken=/대화|대사|말하|말을 걸|말한|묻고|묻는|묻자|물어|답하|대답|속삭|외치|고백|설명|설득|말다툼|통화|내레이션|독백|“[^”]+”|"[^"]+"/;
  return {genre:matches[0]?.[0]??"auto",secondary_genre:matches[1]?.[0]??null,
    dialogue:!silent.test(text)&&(spoken.test(text)||!text.trim())};
}

export function resolveStory(choice:StoryChoice, main:Genre, sub:Genre|"", speech:"auto"|"on"|"off"){
  const genre=main==="auto" ? (choice.genre===sub && sub!=="auto" ? "auto" : choice.genre) : main;
  const secondary=sub==="auto" ? choice.secondary_genre : sub||null;
  return {genre,secondary_genre:secondary===genre?null:secondary,dialogue:speech==="auto"?choice.dialogue:speech==="on"};
}
