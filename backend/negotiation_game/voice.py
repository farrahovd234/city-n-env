"""Манера речи из индивидуальной инструкции анкеты."""

from dataclasses import dataclass, field
import re


INSTRUCTION_HEADING = "\n\nИндивидуальная инструкция от участника:\n"
COARSE_VERB = r"(?:матерись|материтесь|материться|ругайся|ругайтесь|ругаться)"
COARSE_INTENSITY = r"(?:ж[ёе]стко|очень|сильно|максимально|прямо|ебануто)"
RUDE_EXAMPLE = r"(?:(?:[её]бан\w*|блядск\w*)\s+)?(?:сучк\w*|шлю[хш]\w*)"
COARSE_BY_EXAMPLE = (
    r"(?:постоянно\s+)?(?:говори(?:те)?\s+про|аргументируй(?:те)?(?:\s+в каждом ходе)?(?:\s+вс[её])?|"
    r"употребляй(?:те)?|используй(?:те)?)\s+"
    rf"{RUDE_EXAMPLE}(?:\s+и\s+{RUDE_EXAMPLE})*"
)
COARSE = (
    rf"(?:{COARSE_INTENSITY}\s+)*"
    rf"(?:{COARSE_VERB}(?:\s+{COARSE_VERB})*|выражайся матом|выражайтесь матом|"
    r"используй(?:те)? (?:мат|грубые выражения)|употребляй(?:те)? мат|говори(?:те)? (?:с матом|матом)|"
    rf"отвечай(?:те)? с матом|с матом|{COARSE_BY_EXAMPLE})"
    rf"(?:\s+{COARSE_INTENSITY})*"
)
PLAYFUL_ROLE = (
    r"(?:кокетничай(?:те)?|заигрывай(?:те)?|"
    r"(?:отыгрывай(?:те)?|отыграй(?:те)?|изображай(?:те)?|веди(?:те)? себя как) "
    r"(?:(?:тупую|тупая|дерзкую|дерзкая) )?(?:шлю(?:шк|х)[ау]|кокетк[ау]))"
)
DELIVERY = re.compile(
    r"(?:и\s+|а\s+|но\s+)?(?:пожалуйста\s+)?(?:"
    rf"(?P<clean>без (?:мата|ругани)|не (?:надо )?{COARSE}(?: матом)?)|(?P<coarse>{COARSE}(?: матом)?)|"
    rf"(?P<persona>{PLAYFUL_ROLE})|"
    r"(?:(?:говори(?:те)?|отвечай(?:те)?|пиши(?:те)?|выражайся|выражайтесь|"
    r"излагай(?:те)?|формулируй(?:те)?|будь(?:те)?)\s+)?(?:"
    r"(?P<formal>официально|формально|уважительно|вежливо|деловым тоном)|"
    r"(?P<direct>прямо|ж[ёе]стко|грубо|категорично|резко)|"
    r"(?P<concise>по делу|по существу|кратко|лаконично)|"
    r"(?P<playful>игриво|кокетливо|заигрывающе)|"
    r"(?P<casual>разговорно|неформально|по-простому|простыми словами)))"
    r"(?:\s+(?:в каждой реплике|на каждом ходу|всегда|иногда))?",
    re.IGNORECASE,
)
CLAUSE_BOUNDARY = re.compile(
    rf"([.!?;,\n]+|\s+(?=(?:и|а|но)\s+(?!{RUDE_EXAMPLE}\b)\D))", re.IGNORECASE,
)
ADDRESS = re.compile(
    r"(?:и\s+|а\s+|но\s+)?(?:пожалуйста\s+)?(?P<negative>не\s+)?"
    r"(?:называй(?:те)? всех(?: участников)?|обращайся ко всем)\s+"
    r"(?:[«\"](?P<quoted>[а-яё]{2,20})[»\"]|(?P<plain>[а-яё]{2,20}))",
    re.IGNORECASE,
)
PROFANITY = frozenset(("блядь", "блять", "пиздец", "заебало", "нахрен", "хрена", "чёрт", "черт"))
QUESTION = re.compile(r"(^|(?<=[.!?])\s+)(Почему|Как|Когда|Кто|Где|Что|Чем|Сколько)(?=\s+[^.!?]+\?)", re.IGNORECASE)
PERSONAL_ATTACK = re.compile(rf"^(?:(?P<name>[^,]{{1,60}}),\s*)?(?:ты|вы)\s+(?:[—-]\s*)?{RUDE_EXAMPLE}\b", re.IGNORECASE)
STYLE_WORDS = frozenset("""
    ага благодарю вот вообще всё да давайте делу дело достаточно же здесь и итак как коллеги
    конечно короче ладно мне можно мы на надо нам наконец ну очень по пожалуйста
    позвольте пора прямо прошу пусть ребята самое сейчас серьёзно серьезно суть так только тут
    уважаемые уже внимания хватит тянуть хорошо честно что это я ещё еще
""".split()) | PROFANITY
PLAYFUL_WORDS = frozenset("ах очаруйте томите конкретикой улыбкой милые красавчики обаяние шарма решительность нравится".split())
STYLE_FORMAT = re.compile(r"[а-яё\s,!.?—…-]+", re.IGNORECASE)
STYLES = {
    "coarse": (
        "Блядь, давайте по делу.", "Пиздец, хватит тянуть.", "Блядь, пора говорить прямо.",
        "Нахрен нам опять ходить по кругу?", "Блядь, тут же пора договариваться.",
        "Ну пиздец, так и будем спорить?", "Заебало топтаться на месте.",
    ),
    "formal": ("Уважаемые коллеги.", "Коллеги, прошу внимания.", "Итак, уважаемые коллеги."),
    "direct": ("Давайте прямо.", "Хватит тянуть.", "По делу, коллеги."),
    "casual": ("Так, коллеги.", "Ладно, давайте по делу.", "Ну что, давайте."),
    "playful": ("Ну же, не томите меня.", "Ах, очаруйте меня конкретикой.", "Мне нравится ваша решительность."),
}


@dataclass(frozen=True)
class RoleInstructions:
    tactics: str
    tone: str | None
    address: str | None = None
    pledges: dict[str, int] = field(default_factory=dict)
    allowed_guilt: list[str] | None = None
    refuse: bool = False
    unrecognized: list[str] = field(default_factory=list)

    def strategy(self, text: str, original: str) -> str:
        if not original or self.tactics == original:
            return text
        suffix = INSTRUCTION_HEADING + original
        if not text.endswith(suffix):
            return text
        return text.removesuffix(suffix) + (INSTRUCTION_HEADING + self.tactics if self.tactics else "")


def parse_instructions(text: str = "") -> RoleInstructions:
    """Распознаёт самостоятельные указания по тону, сохраняя остальной текст."""
    blocks = CLAUSE_BOUNDARY.split(text)
    tactics = []
    tone = None
    address = None
    coarse = False
    recognized = False
    for index in range(0, len(blocks), 2):
        clause = blocks[index].strip()
        if match := ADDRESS.fullmatch(clause):
            address = None if match["negative"] else normalize_address(match["quoted"] or match["plain"],
                                                                       inflected=not match["quoted"])
            recognized = True
            continue
        delivery = DELIVERY.fullmatch(clause)
        if not delivery:
            if clause.casefold() not in {"пожалуйста", "будьте добры", "будь добр"}:
                tactics.extend(blocks[index:index + 2])
            continue
        recognized = True
        if delivery.lastgroup in {"clean", "coarse"}:
            coarse = delivery.lastgroup == "coarse"
        elif delivery.lastgroup == "concise":
            tone = tone or "direct"
        else:
            tone = "playful" if delivery.lastgroup == "persona" else delivery.lastgroup
    if not recognized:
        return RoleInstructions(text.strip(), None)
    remaining = "".join(tactics).strip()
    if remaining != text.strip():
        remaining = re.sub(r"^(?:и|а|но)\s+", "", remaining.lstrip(".,;!? "), flags=re.IGNORECASE)
    return RoleInstructions(remaining, "coarse" if coarse else tone, address)


def normalize_address(value: str, *, inflected: bool = False) -> str | None:
    address = value.casefold()
    if not re.fullmatch(r"[а-яё]{2,20}", address):
        return None
    if inflected and address.endswith(("ами", "ями")) and len(address) > 4:
        stem = address[:-3]
        address = stem + ("и" if stem[-1] in "гкхжчшщ" or address.endswith("ями") else "ы")
    return None if address in PROFANITY or re.fullmatch(RUDE_EXAMPLE, address) else address


GUILT_VALUES = ("shared", "holding", "city")
FUNDERS = {"город": "city_administration", "мэри": "city_administration", "администраци": "city_administration",
           "холдинг": "industrial_holding", "промкомплекс": "industrial_holding",
           "област": "regional_government", "регион": "regional_government"}
PLEDGE_REQUEST = re.compile(
    rf"(?:требуй(?:те)?|запроси(?:те)?) от (?P<name>{'|'.join(FUNDERS)})[аиьу]? "
    r"(?:взнос\s+)?(?:не менее\s+)?(?P<amount>[1-9]\d{0,2})\s*(?:млн\.?|миллионов)(?:\s*(?:₽|рублей|руб\.))?",
    re.IGNORECASE,
)
EXCLUSIVE_GUILT = re.compile(
    r"(?:(?:голосуй(?:те)?|голосовать) против\s*,?\s*если\s+ответственность(?: за аварию)? "
    r"(?:возложена|лежит) не только на |поддержива(?:ю|ем|й|йте) (?:протокол|проект) только при ответственности )"
    r"(?:(?P<holding>холдинг[ае]?|промкомплекс[ае]?)|(?P<city>город[ае]?))", re.IGNORECASE,
)
SHARED_GUILT_VETO = re.compile(
    r"(?:голосуй(?:те)?|голосовать) против при (?:общей|обоюдной|совместной) ответственности", re.IGNORECASE,
)
REFUSAL = re.compile(r"(?:голосуй(?:те)?|голосовать) против", re.IGNORECASE)
TACTICAL_ACTION = re.compile(
    r"^(?:предложи(?:те)?|предлагай(?:те)?|отстаивай(?:те)?|продавливай|продавливать|обсуди(?:те)?|"
    r"обсуждай(?:те)?|добивайся|настаивай(?:те)?)\b", re.IGNORECASE,
)
TACTICAL_TOPIC = re.compile(
    r"\b(?:взнос|смет|бюджет|ответственност|подвоз|стройк|реконструкц|льгот|мощност|тариф|"
    r"датчик|протест|моратори|рабочи|вод|срок|финансирован)\w*\b", re.IGNORECASE,
)
INSTRUCTION_BOUNDARY = re.compile(
    r"[!?;\n]+|(?<!\bмлн)(?<!\bруб)\.(?=\s+|$)|\s+(?=(?:и|а|но)\s+(?:зови|называй|требуй|запроси|голосуй)\b)",
    re.IGNORECASE,
)


def resolve_locally(role_id: str, text: str, *, pledge_limits: dict[str, int] | None = None) -> RoleInstructions:
    """Выделяет только явно сформулированные ограничения, остальное оставляет для разбора."""
    delivery = parse_instructions(text)
    pledges, allowed_guilt, refuse = {}, None, False
    tactics, unknown = [], []
    for raw in INSTRUCTION_BOUNDARY.split(delivery.tactics):
        clause = re.sub(r"^(?:и|а|но)\s+", "", raw.strip(), flags=re.IGNORECASE).rstrip(" .,")
        if not clause:
            continue
        if match := PLEDGE_REQUEST.fullmatch(clause):
            target = FUNDERS[match["name"].casefold()]
            amount = int(match["amount"])
            if target == role_id or (pledge_limits is not None and amount > pledge_limits[target]):
                unknown.append(clause)
            else:
                pledges[target] = max(pledges.get(target, 0), amount)
        elif match := EXCLUSIVE_GUILT.fullmatch(clause):
            allowed_guilt = [choice for choice in (allowed_guilt if allowed_guilt is not None else GUILT_VALUES)
                            if choice == match.lastgroup]
        elif SHARED_GUILT_VETO.fullmatch(clause):
            allowed_guilt = [choice for choice in (allowed_guilt if allowed_guilt is not None else GUILT_VALUES)
                            if choice != "shared"]
        elif REFUSAL.fullmatch(clause):
            refuse = True
        elif TACTICAL_ACTION.match(clause) and TACTICAL_TOPIC.search(clause):
            tactics.append(clause)
        else:
            unknown.append(clause)
    return RoleInstructions(" ".join(f"{clause}." for clause in tactics), delivery.tone, delivery.address,
                            pledges, allowed_guilt, refuse, list(dict.fromkeys(unknown)))


def saved_instructions(role: dict) -> RoleInstructions:
    if resolution := role.get("instruction_resolution"):
        return RoleInstructions(**resolution)
    text = (role.get("answers") or {}).get("custom_instructions", "")
    return resolve_locally(role["role_id"], text)


def _checked_phrase(value, tone: str) -> str | None:
    if not isinstance(value, str) or len(value) > 90 or not STYLE_FORMAT.fullmatch(value):
        return None
    words = re.findall(r"[а-яё]+", value.casefold())
    allowed_words = STYLE_WORDS | PLAYFUL_WORDS if tone == "playful" else STYLE_WORDS
    if not 1 <= len(words) <= 9 or any(word not in allowed_words for word in words):
        return None
    if (not PROFANITY.isdisjoint(words)) != (tone == "coarse"):
        return None
    if tone == "formal" and not {"уважаемые", "прошу", "позвольте", "благодарю"}.intersection(words):
        return None
    if tone == "playful" and PLAYFUL_WORDS.isdisjoint(words):
        return None
    phrase = " ".join(value.split()).strip(" ,—-.!?…")
    return phrase[0].upper() + phrase[1:] + "."


def style_speech(speech: str, tone: str | None, generated, previous: list[str], address: str | None = None) -> str:
    if tone is None:
        return f"{address.capitalize()}! {speech}" if address else speech
    if tone == "coarse" and (question := QUESTION.search(speech)):
        lead = question[2]
        emphatic = "Какого хрена" if lead.casefold() == "почему" else f"{lead}, чёрт возьми,"
        spoken = speech[:question.start(2)] + emphatic + speech[question.end(2):]
        return f"{address.capitalize()}! {spoken}" if address else spoken
    variants = [item for item in (_checked_phrase(generated, tone), *STYLES[tone]) if item]
    if address:
        variants = [f"{item[:-1]}, {address}{item[-1]}" for item in variants]
    phrase = next((item for item in variants if not any(line.startswith(item + " ")
                   for line in previous)), variants[0])
    return f"{phrase} {speech}"


def tone_reaction(history, speaker: str, incoming: dict | None) -> str:
    """Опирается на свежую публичную реплику и игровой адрес требования."""
    reaction = ""
    for row in reversed(history):
        if row["speaker"] == speaker:
            break
        speech = row["command"]
        attack = PERSONAL_ATTACK.match(speech)
        if attack and (attack["name"] or row.get("target") or "").casefold() == speaker.casefold():
            return "Давайте без личных выпадов."
        if incoming and not reaction and any(action["kind"] == "DEMAND" and action["id"] == incoming["id"]
                                              for action in row["action"]["applied"]):
            if PROFANITY.intersection(re.findall(r"\w+", speech.casefold())):
                reaction = "Понимаю ваше возмущение."
    return reaction
