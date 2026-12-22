from getpass import getpass
from werkzeug.security import generate_password_hash
from pathlib import Path
import os

env_file = Path(".env")

if not env_file.exists():
    raise SystemExit(".env file not found.")

values = {}

for line in env_file.read_text().splitlines():
    if "=" in line:
        key, value = line.split("=", 1)
        values[key] = value

choice = input("Change which password? (viewer/admin): ").strip().lower()

if choice not in ("viewer", "admin"):
    raise SystemExit("Invalid choice.")

new_password = getpass("Enter new password: ")

if len(new_password) < 8:
    raise SystemExit("Password must be at least 8 characters.")

key = "VIEWER_PASSWORD_HASH" if choice == "viewer" else "ADMIN_PASSWORD_HASH"
values[key] = generate_password_hash(new_password)

env_file.write_text(
    "".join(f"{k}={v}\n" for k, v in values.items())
)

os.chmod(env_file, 0o600)

print("Password changed successfully.")