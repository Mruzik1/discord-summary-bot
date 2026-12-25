import re

TOPIC_SECTIONS = ("decisions", "next_steps", "open_questions")

_FIELDS = ("digest", "participants", "references", *TOPIC_SECTIONS, "part", "continued", "empty",
           "messages", "topics", "activity", "anonymous")

_LABELS = {
    "en": ("Discord digest", "Participants", "Message references", "Decisions", "Next steps",
           "Open questions", "Part {index}/{total}", "continued", "No substantive topics",
           "Messages", "Topics", "Hourly activity", "a participant"),
    "sk": ("Súhrn Discordu", "Účastníci", "Odkazy na správy", "Rozhodnutia", "Ďalšie kroky",
           "Otvorené otázky", "Časť {index}/{total}", "pokračovanie", "Žiadne podstatné témy",
           "Správy", "Témy", "Aktivita podľa hodín", "niekto"),
    "cs": ("Souhrn Discordu", "Účastníci", "Odkazy na zprávy", "Rozhodnutí", "Další kroky",
           "Otevřené otázky", "Část {index}/{total}", "pokračování", "Žádná podstatná témata",
           "Zprávy", "Témata", "Aktivita po hodinách", "někdo"),
    "pl": ("Podsumowanie Discorda", "Uczestnicy", "Linki do wiadomości", "Decyzje", "Kolejne kroki",
           "Otwarte pytania", "Część {index}/{total}", "ciąg dalszy", "Brak istotnych tematów",
           "Wiadomości", "Tematy", "Aktywność według godzin", "ktoś"),
    "de": ("Discord-Zusammenfassung", "Teilnehmende", "Nachrichtenlinks", "Entscheidungen", "Nächste Schritte",
           "Offene Fragen", "Teil {index}/{total}", "Fortsetzung", "Keine wesentlichen Themen",
           "Nachrichten", "Themen", "Aktivität pro Stunde", "jemand"),
    "es": ("Resumen de Discord", "Participantes", "Enlaces a mensajes", "Decisiones", "Próximos pasos",
           "Preguntas abiertas", "Parte {index}/{total}", "continuación", "Sin temas relevantes",
           "Mensajes", "Temas", "Actividad por hora", "una persona"),
    "fr": ("Résumé Discord", "Participants", "Liens vers les messages", "Décisions", "Prochaines étapes",
           "Questions ouvertes", "Partie {index}/{total}", "suite", "Aucun sujet de fond",
           "Messages", "Sujets", "Activité par heure", "une personne"),
    "uk": ("Підсумок Discord", "Учасники", "Посилання на повідомлення", "Рішення", "Наступні кроки",
           "Відкриті питання", "Частина {index}/{total}", "продовження", "Немає суттєвих тем",
           "Повідомлення", "Теми", "Активність за годинами", "хтось"),
    "ru": ("Сводка Discord", "Участники", "Ссылки на сообщения", "Решения", "Следующие шаги",
           "Открытые вопросы", "Часть {index}/{total}", "продолжение", "Нет существенных тем",
           "Сообщения", "Темы", "Активность по часам", "кто-то"),
}
_NEUTRAL = ("Discord", "👥", "↗", "✓", "→", "?", "{index}/{total}", "↳", "—",
            "•", "◇", "↗", "…")
_MORE = {
    "en": "+{count} more in Overview",
    "sk": "+{count} ďalších v prehľade",
    "cs": "+{count} dalších v přehledu",
    "pl": "+{count} pozostałych w przeglądzie",
    "de": "+{count} weitere in der Übersicht",
    "es": "+{count} más en la vista general",
    "fr": "+{count} autres dans la vue d’ensemble",
    "uk": "+{count} інших в огляді",
    "ru": "+{count} других в обзоре",
}


def language_code(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z]{2,3}(?:[-_][a-zA-Z0-9]{2,8})*", value.lower()):
        return "und"
    return re.split("[-_]", value.lower(), maxsplit=1)[0]


def language_labels(language):
    code = language_code(language)
    return dict(zip(_FIELDS, _LABELS.get(code, _NEUTRAL))) | {
        "more_references": _MORE.get(code, "+{count} ↗"),
    }
