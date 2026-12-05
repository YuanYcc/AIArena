-- 保留现有账户的 TOTP 要求；只有主办方在服务器上创建的 AdminAA 可使用仅密码模式。
ALTER TABLE admin_user ADD COLUMN totp_required boolean NOT NULL DEFAULT true;
ALTER TABLE admin_user ADD CONSTRAINT admin_password_only_account CHECK(totp_required OR id='AdminAA');
