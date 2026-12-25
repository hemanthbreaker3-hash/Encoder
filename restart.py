import logging
import os
from os import execl as osexecl, getenv, path as ospath
from subprocess import run as srun
from sys import executable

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
        logging.info("ALONEKINGSTAR: Successfully updated from UPSTREAM_REPO.")
    else:
        logging.error("ALONEKINGSTAR: Failed updating from UPSTREAM_REPO. Check your repository URL/branch.")
else:
    logging.info("ALONEKINGSTAR: UPSTREAM_REPO not set; restarting with local code.")

osexecl(executable, executable, "-m", "VideoEncoder")
