USER = "user@example.com"
PASSWORD = None
MAILBOX = "shared@example.com"
POLL_INTERVAL = 60
MARK_CATEGORY = "RNR"
WORK_STATISTICS_FIELDS = ["start_utc","end_utc","code","operator","subject","sender"]
WORK_STATISTICS_PATH = None
WORK_STATISTICS_PENDING_PATH = None
_stop = None
def configure_runtime(user, password, mailbox, stop_event, log_callback=None,
                      mail_callback=None, ai_callback=None, poll_callback=None,
                      record_callback=None):
    global _stop, _cbs
    _stop = stop_event
    _cbs = dict(log=log_callback, mail=mail_callback, ai=ai_callback,
                poll=poll_callback, rec=record_callback)
def main():
    import time
    from datetime import datetime, timezone, timedelta
    c = _cbs
    if c["log"]: c["log"]("Подключение к Exchange…")
    if c["mail"]: c["mail"]("Вход выполнен", "Соединение установлено.")
    now = datetime.now(timezone.utc)
    for i in range(1, 4):
        if _stop and _stop.is_set(): break
        time.sleep(0.3)
        if c["poll"]: c["poll"](i)
        if c["ai"]: c["ai"]("Запрос отправлен", f"Письмо #{i}")
        if c["rec"]:
            c["rec"]({"subject": f"Заявка №{i}", "sender": "ivanov@corp.ru",
                      "time": now + timedelta(minutes=i), "ok": i != 2,
                      "detail": "помечено В80" if i != 2 else "ошибка ИИ"})
        if i == 2 and c["ai"]: c["ai"]("Ошибка ответа", "Шлюз вернул некорректный JSON")
    return None
