"""Opt-in fixed release executor. All paths/images are provisioned by the deployer.

The HTTP caller can only supply the approved release fingerprint and old Head
generation, never an image URL, command, environment, project or file path.
"""
from datetime import datetime
import hashlib
import os
from pathlib import Path
import re
import subprocess

import stage_control as control

RELEASE=re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}")
IMAGE_ID=re.compile(r"sha256:[0-9a-f]{64}")
PROFILES=("aura","cascade_judge_9b")
TIMEOUT=2100


def configured_image(directory):
    # Never source the environment file as shell code.
    try:
        env=directory/".env.pipeline"
        if env.stat().st_size>131072:
            raise ValueError()
        rows=[line[len("OMNI_IMAGE="):] for line in env.read_text().splitlines() if line.startswith("OMNI_IMAGE=")]
        if len(rows)!=1 or not RELEASE.fullmatch(rows[0]):
            raise ValueError()
        return rows[0]
    except (OSError,ValueError,UnicodeError):
        raise control.Rejected("release_not_prepared") from None


def fingerprint(image):
    return hashlib.sha256(("release:"+image).encode()).hexdigest()


class Release:
    def __init__(self,directory,project,profile,runner=control.run,execute=subprocess.run):
        self.directory=Path(directory)
        if (not self.directory.is_absolute() or self.directory==Path("/")
                or self.directory.resolve()!=self.directory or project!="omniduplex-stages"
                or profile not in PROFILES):
            raise ValueError("Invalid release deployment configuration")
        self.project,self.profile,self.runner,self.execute=project,profile,runner,execute

    def prepared(self):
        image=configured_image(self.directory)
        image_id=self.runner(["image","inspect","--format","{{.Id}}",image]).strip()
        if not IMAGE_ID.fullmatch(image_id):
            raise control.Rejected("release_image_unavailable")
        rows=control.inventory(self.project,self.profile,self.runner)
        required=("head",*control.PROFILES[self.profile])
        selected=[]
        for stage in required:
            matches=[r for r in rows if r["service"]==stage]
            if len(matches)!=1 or not matches[0]["running"] or matches[0]["external"]=="1":
                raise control.Rejected("release_baseline_unavailable")
            selected.append(matches[0])
        head=selected[0]
        current=[self.runner(["inspect","--format","{{.Image}}",r["id"]]).strip() for r in selected]
        if any(not IMAGE_ID.fullmatch(v) for v in current):
            raise control.Rejected("release_image_unavailable")
        return image,image_id,head,all(v==image_id for v in current)

    def status(self):
        try:
            image,image_id,head,installed=self.prepared()
            return dict(version=1,profile=self.profile,release_ref=fingerprint(image),
                image_id=image_id,replica=head["id"][:12],started_at=head["started"],installed=installed)
        except (control.Rejected,OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
            raise control.Rejected("release_not_prepared") from None

    def run(self,body):
        try:
            image,image_id,head,_=self.prepared()
            started=datetime.fromisoformat(head["started"].replace("Z","+00:00"))
            expected=datetime.fromisoformat(body["started_at"].replace("Z","+00:00"))
        except (control.Rejected,OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError):
            raise control.Rejected("release_not_prepared") from None
        if fingerprint(image)!=body["release_ref"]:
            raise control.Rejected("release_identity_changed")
        if head["id"][:12]!=body["replica"] or started!=expected:
            raise control.Rejected("stale_target")
        # Use the immutable script from this Agent image, not code on the
        # mounted deployment directory. No host shell or arbitrary arguments.
        env={"PATH":os.environ.get("PATH","/usr/local/bin:/usr/bin:/bin"),
             "HOME":"/state","DOCKER_HOST":"unix:///var/run/docker.sock",
             "OMNI_STAGE_DEPLOY_DIR":str(self.directory),
             "OMNI_STAGE_LOCK_FILE":"/run/stage-maintenance.lock",
             "OMNI_STAGE_LOCK_READONLY":"1","OMNI_CONFIRM_DRAINED":"1",
             "OMNI_RELEASE_PREPULLED":"1","OMNI_IMAGE":image,
             "OMNI_EXPECTED_RELEASE_REF":body["release_ref"],
             "OMNI_EXPECTED_HEAD_ID":head["id"],"OMNI_EXPECTED_HEAD_STARTED_AT":head["started"]}
        try:
            self.execute(["/bin/sh","/srv/control/_stages.sh",self.profile,"upgrade"],
                env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                timeout=TIMEOUT,check=True)
            new_image,new_id,new_head,installed=self.prepared()
            if (new_image!=image or new_id!=image_id or not installed
                    or new_head["id"]==head["id"]):
                return {"state":"unknown","code":"release_verification_failed"}
            return {"state":"service_routable","code":None}
        except (OSError,ValueError,TypeError,KeyError,control.Rejected,subprocess.SubprocessError):
            return {"state":"unknown","code":"release_execution_uncertain"}
