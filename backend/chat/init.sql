CREATE TABLE IF NOT EXISTS accounts (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    username VARCHAR(40) CHARACTER SET ascii COLLATE ascii_bin NOT NULL UNIQUE,
    password_hash VARCHAR(161) CHARACTER SET ascii NOT NULL,
    role ENUM('admin', 'user') NOT NULL,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    daily_request_limit INT UNSIGNED CHECK(daily_request_limit > 0),
    output_token_limit INT UNSIGNED CHECK(output_token_limit > 0),
    created_at BIGINT UNSIGNED,
    last_login_at BIGINT UNSIGNED
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS sessions (
    digest CHAR(64) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    account_id BIGINT UNSIGNED NOT NULL,
    expires BIGINT UNSIGNED NOT NULL,
    INDEX sessions_account (account_id, expires),
    FOREIGN KEY (account_id) REFERENCES accounts(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS chats (
    id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    account_id BIGINT UNSIGNED NOT NULL,
    title VARCHAR(56) NOT NULL,
    updated BIGINT UNSIGNED NOT NULL,
    INDEX chats_owner (account_id, updated DESC),
    FOREIGN KEY (account_id) REFERENCES accounts(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS messages (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
    chat_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    role ENUM('user', 'assistant') NOT NULL,
    content MEDIUMTEXT NOT NULL,
    INDEX messages_chat (chat_id, id),
    FOREIGN KEY (chat_id) REFERENCES chats(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS chat_model_selection (
    chat_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin PRIMARY KEY,
    model_id VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    FOREIGN KEY (chat_id) REFERENCES chats(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS daily_usage (
    account_id BIGINT UNSIGNED NOT NULL,
    day DATE NOT NULL,
    requests INT UNSIGNED NOT NULL,
    PRIMARY KEY (account_id, day),
    FOREIGN KEY (account_id) REFERENCES accounts(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS truncated_replies (
    message_id BIGINT UNSIGNED NOT NULL PRIMARY KEY,
    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS chat_requests (
    account_id BIGINT UNSIGNED NOT NULL,
    request_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    chat_id CHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    fingerprint CHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    PRIMARY KEY (account_id, request_id),
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
