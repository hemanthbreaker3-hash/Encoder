import logging
from os import getenv, path as ospath
from subprocess import run as srun

from dotenv import load_dotenv

if ospath.exists("config.env"):
    load_dotenv("config.env")

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.FileHandler("log.txt"), logging.StreamHandler()],
    level=logging.INFO,
)

UPSTREAM_REPO = (getenv("UPSTREAM_REPO") or "").strip()
UPSTREAM_BRANCH = (getenv("UPSTREAM_BRANCH") or "master").strip()

if UPSTREAM_REPO:
    if ospath.exists(".git"):
        srun(["rm", "-rf", ".git"])

    update = srun(
        [
            f"git init -q "
            f"&& git add . "
            f"&& git commit -sm update -q "
            f"&& git remote add origin {UPSTREAM_REPO} "
            f"&& git fetch origin -q "
            f"&& git reset --hard origin/{UPSTREAM_BRANCH} -q"
        ],
        shell=True,
    )

    if update.returncode == 0:
        logging.info("ALONEKINGSTAR: Successfully updated with latest commit from UPSTREAM_REPO.")
    else:
        logging.error("ALONEKINGSTAR: Something went wrong while updating, check UPSTREAM_REPO if valid or not!")
else:
    logging.info("ALONEKINGSTAR: UPSTREAM_REPO is not configured. Skipping git update.")
