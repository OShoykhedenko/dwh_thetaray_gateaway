TRUNCATE TABLE thetaray_results;
TRUNCATE TABLE transactions, devicelogins, clients RESTART IDENTITY CASCADE;

INSERT INTO clients (id, name) VALUES
  (1, 'Alice'),
  (2, 'Bob'),
  (3, 'Charlie');

INSERT INTO transactions (clientid, amount, optime) VALUES
  (1, 100.00, '2026-02-25 07:30:00'),
  (1, 200.00, '2026-02-25 08:30:00'),
  (2,  50.00, '2026-02-25 10:05:00'),
  (3, 999.00, '2026-02-26 11:00:00');

INSERT INTO devicelogins (clientid, deviceid, logintime) VALUES
  (1, 'device-A', '2026-02-25 06:55:00'),
  (1, 'device-B', '2026-02-25 09:10:00'),
  (2, 'device-X', '2026-02-25 10:30:00'),
  (2, 'device-X', '2026-02-25 10:35:00'),
  (3, 'device-Z', '2026-02-26 09:30:00');