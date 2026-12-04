from flask_login import LoginManager
from flask_migrate import Migrate
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect

db = SQLAlchemy()
migrate = Migrate()
login_manager = LoginManager()
csrf = CSRFProtect()


# До появления модели User (S1-M) все посетители анонимны. Без загрузчика
# любое обращение к current_user в шаблоне завершается ошибкой.
@login_manager.user_loader
def load_user(user_id: str):
    return None
