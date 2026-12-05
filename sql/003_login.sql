ALTER TABLE admin_user ADD COLUMN failed_otp smallint NOT NULL DEFAULT 0;
ALTER TABLE admin_user ADD COLUMN otp_window timestamptz;
