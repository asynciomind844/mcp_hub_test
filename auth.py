"""Command-line entry point for setting the administrator password."""

from getpass import getpass

from app.security import set_password

if __name__ == "__main__":
    password = getpass("Новый пароль администратора (12–256 символов): ")
    if password != getpass("Повторите пароль: "):
        raise SystemExit("Пароли не совпадают")
    try:
        set_password(password)
    except ValueError as exc:
        raise SystemExit(str(exc))
    print("Пароль сохранён. Предыдущие сессии завершены.")
