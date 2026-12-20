"""Short, in-character reactions, distinct from dialogue and narration."""
import re


# Keep this short enough for individual shots. Examples describe choices, not a script.
REACTION_CUE = "표정이 변할 때만 짧은 감탄사(앗·와), 웃음, 한숨 중 맞는 소리 하나를 동작에 맞춰 또렷이. 화면 밖 목소리 추가 금지."
SHORT_CUE = "표정에 맞는 짧은 감탄사·웃음·한숨만 또렷이."
INTERJECTION = re.compile(r"(?:앗+|아+|헉+|우?와+|후+|휴+|으악+|윽+|아휴+|어머+|하하+|호호+|헤헤+|킥킥+)[.!?…~！]*")


def is_interjection(text):
    # Never strip real words from phrases such as "와, 여기 봐!".
    return bool(INTERJECTION.fullmatch(text.strip()))


def wants_quiet(text):
    return bool(re.search(
        r'무음|음악만|환경음만|효과음만|(?:감탄사|리액션|목소리|음성|사람\s*소리|웃음소리)\s*'
        r'(?:도|는|은|을|를)?\s*(?:없|빼|금지|제외|끄|꺼|off|불필요)|music only|no (?:voices?|vocals?)\b',
        text, re.I))
