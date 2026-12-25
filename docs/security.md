# Security

This page maps the app to the [OWASP Top 10:2025](https://owasp.org/Top10/2025/).
It lists what the code does, which tests check it and what can still go wrong.
Tests without a file name are in `tests/test_security.py`.

| Category | Controls | Tests | Remaining risk |
|---|---|---|---|
| A01 Broken access control | Every data route needs a login and checks the owner. A record without an owner belongs to nobody. Uploaded images are found only in the folder of their user. Browsers may not send POST requests from other sites. No route fetches an address that a user supplies. | `test_every_data_route_needs_a_login`, `test_another_users_data_is_refused`, `test_an_ownerless_dataset_is_nobodys`, `test_requests_from_other_sites_are_refused`, `tests/test_upload_access.py` | There are no roles. The person who uploads a dataset may also override its poisoning block. |
| A02 Security misconfiguration | The server listens on `127.0.0.1` only. The debugger is off by default. Responses carry a content security policy and headers against framing and type guessing. Request size is limited per route. | `test_security_headers_and_cookie`, `test_large_requests_are_refused_before_login` | Styles may be inline, because the interface needs it. Fonts come from Google. The built-in Flask server is not meant for public traffic. |
| A03 Supply chain | `requirements.txt` sets minimum versions without known holes that affect this app. The frontend has a lock file. CI scans it, and GitHub reviews new dependencies. | CI | Python packages are not locked by hash, and CI does not scan them. Pillow 13.0.0 has CVE-2026-137940 without a fix. It needs `ImageMath`, which this app does not use. |
| A04 Cryptography | Passwords are stored as salted scrypt hashes. Sessions are signed with a random key per machine. The database connection needs TLS. | `tests/test_auth.py` | The app itself speaks HTTP. Put an HTTPS proxy in front and set `APP_HTTPS=1`. The database certificate is not verified. Files on disk are not encrypted. |
| A05 Injection | SQL values are bound. User text never becomes part of a file path. Line breaks are removed from logged names. CSV cells cannot start a formula. React escapes all text. | `test_user_text_cannot_forge_log_lines`, `test_csv_export_has_no_formulas`, `test_samples_are_chosen_by_name`, `test_dataset_images_cannot_leave_their_folder` | None known. |
| A06 Insecure design | ZIP files are measured before they are unpacked. Checkpoints cannot ask for huge models. Only JPG and PNG files up to 64 megapixels are decoded. The client cannot choose a weaker rate limit. | `test_dataset_size_is_checked_before_unpacking`, `test_compressed_checkpoints_are_measured`, `test_a_huge_picture_in_a_small_file_is_refused`, `test_the_client_cannot_turn_the_rate_limit_off` | Users have no disk quota. One user can fill the training queue of four jobs. |
| A07 Authentication | Five failed logins to an account from one address pause it for 15 minutes. All failures give the same answer. A new password ends old sessions. Sessions end after 7 days. Google sign-in never opens an account that was made with a password. | `test_password_guessing_is_limited`, `test_a_new_password_ends_old_sessions`, `test_google_login_does_not_take_over_a_password_account`, `test_every_failed_login_gives_the_same_answer` | Emails are not verified, so sign-up still shows whether an email is taken. There is no second factor. Logging out does not cancel a copied cookie. See the note on limits below. |
| A08 Integrity failures | Model files are loaded without running code from them. Detector code, detector files and the default weights are checked against stored hashes before each analysis. | `test_detector_weights_cannot_run_code`, `tests/test_integrity.py` | Someone who can write to the app folder can also change the hashes. Weights that are already in memory are not checked again. |
| A09 Logging and alerting | Logins, failed logins, sign-ups, blocks and failures are logged with a time. Five failed logins also appear in the security log of the account. | `test_failed_logins_are_logged_with_a_time`, `test_password_guessing_is_limited` | Nobody is emailed. The log file is not rotated or protected from changes. |
| A10 Exceptional conditions | A damaged account file stops logins and is never saved over. Damaged registries are set aside. Bad input gives a clear error, and internal errors go to the log only. | `test_damaged_account_file_is_never_replaced`, `test_a_damaged_registry_is_kept`, `test_an_odd_dataset_upload_is_a_clean_error`, `test_errors_do_not_show_internals` | Analysis continues when a detector or the default weights are missing. The result then says that the check was unavailable. Training is allowed when the poisoning scan could not run. |

## Login limits

Limits are kept in memory. They start again when the app restarts, and each server
process has its own. Behind a proxy all visitors share one address, so failed guesses by
one visitor also pause password logins to that account for the others. The limit counts
per account and address. It does not look for guesses spread over many of them.

## Integrity hashes

`config/integrity.json` holds the hashes of protected files. After you change one of
them on purpose, run `python modelinti.py` and commit the result. A test fails when
this is forgotten.

## Photo detector

`Detection/adversarial.py` checks analyzed photos with weights that are part of this
repository. It replaces a detector that needed two private files. The app no longer reads
`adv_model.pt`, `victim_resnet50.pt` or `config/integrity.local.json`, so you can delete them.

Because the weights are public, someone can build an attack that the detector does not see.
In our test this always worked. Treat a warning as useful and a pass as no proof. The
README lists the measured results.

## After updating from an older version

1. Run `pip install -r requirements.txt`. Older PyTorch versions are not safe with
   untrusted model files.
2. Older versions linked Google sign-in to an existing password account with the same
   email. This prints the accounts that have both:

   ```powershell
   python -c "import json; [print(k) for k, v in json.load(open('auth/users.json', encoding='utf-8')).items() if v.get('google_id') and v.get('password_hash')]"
   ```

   Set a new password for each with `python -m auth.set_password NAME`. This also signs
   out every open session of the account.

## Not tested

- A real Google sign-in. The tests use a stand-in for Google.
- A real PostgreSQL server, a proxy or HTTPS.
- Analysis on a GPU.
- Windows.
- Load and denial of service. Only the single limits above are tested.
