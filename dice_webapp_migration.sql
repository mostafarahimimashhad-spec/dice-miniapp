-- Run once against the same SQLite database used by the bot.
CREATE TABLE IF NOT EXISTS dice_webapp_rounds (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    stake INTEGER NOT NULL,
    roll INTEGER NOT NULL,
    percent INTEGER NOT NULL,
    delta INTEGER NOT NULL,
    balance_after INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(request_id, user_id),
    FOREIGN KEY(user_id) REFERENCES users(user_id)
);
