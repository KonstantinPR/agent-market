from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", env_file_encoding="utf-8")

    pg_user: str = "postgres"
    pg_password: str = "postgres"
    pg_host: str = "localhost"
    pg_port: int = 5432
    pg_database: str = "agent_market"

    sync_days_default: int = 30
    testing_mode: bool = True
    app_host: str = "127.0.0.1"
    app_port: int = 8000

    wb_api_key: str = ""
    wb_finance_api_key: str = ""
    wb_finance_api_key_2: str = ""
    # Токен WB для связки «ИП Прудников · WB» (полный доступ: контент, аналитика,
    # статистика, финансы, цены). Один токен закрывает standard/finance/finance2.
    wb_api_token_ip_2: str = ""
    ozon_client_id: str = ""
    ozon_api_key: str = ""
    yandex_disk_token: str = ""

    default_net_cost: float = 500.0

    #: XYZ-анализ (стабильность спроса) в разделе «Обзор».
    #: Окно, месяцев (включая текущий); минимум активных месяцев, чтобы попасть
    #: в X/Y/Z (иначе класс «Новинка»); квантили CV для терцильных порогов X/Y/Z.
    xyz_window_months: int = 12
    xyz_min_active_months: int = 6
    xyz_x_cv_quantile: float = 0.33
    xyz_y_cv_quantile: float = 0.67

    #: Корень Dropbox-хранилища, куда «Массовые действия → Обновить аналитику
    #: на диск» перезаписывает Excel-отчёты Прибыльности. Внутри — папка
    #: компании (companies.analytics_dir) и подпапка WB/OZON.
    analytics_root: str = r"E:\Мой диск"

    photos_root: str = r"C:\YandexDisk\ФОТОГРАФИИ"
    #: Облачная папка Яндекс.Диска для отчётов и «Нашего склада» (T-80).
    #: Путь внутри Диска (начинается с «/»), а не локальная папка синхронизации.
    yandex_reports_dir: str = "/agent_market"
    thumbs_dir: str = "data/thumbs"

    #: «Автоматизация → Обработка лиц»: отдельный проект с onnxruntime,
    #: mediapipe и GFPGAN. Оттуда берутся brand_batch.py, его venv-питон и
    #: модели (models/*.onnx, models/*.npz).
    face_retouch_dir: str = r"C:\Users\1\Documents\Default Project\face-retouch"
    #: Папка-исходник по умолчанию, пока пользователь не выбрал свою
    #: (последняя выбранная запоминается в data/faces/last_source.txt).
    face_source_default: str = ""
    #: «Автоматизация → Кроп изображений → вырезание модели»: папка с моделью
    #: u2net.onnx (пусто — ~/.u2net). Модель (~176 МБ) скачивается один раз
    #: при первом запуске и дальше работает офлайн.
    seg_model_dir: str = ""
    thumb_max_px: int = 800
    thumb_quality: int = 82

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.pg_user}:{self.pg_password}"
            f"@{self.pg_host}:{self.pg_port}/{self.pg_database}"
        )

    @property
    def admin_database_url(self) -> str:
        return (
            f"postgresql+psycopg2://{self.pg_user}:{self.pg_password}"
            f"@{self.pg_host}:{self.pg_port}/postgres"
        )

    @property
    def mock_dir(self) -> Path:
        return BASE_DIR / "data" / "mock"


settings = Settings()