"""Compare pulled images with the containers belonging to a Compose project."""
import json
import subprocess
import sys


def images_changed(run, project, images):
    listing = run(
        "ps", "-a", "--no-trunc", "--filter", f"label=com.docker.compose.project={project}",
        "--format", '{{.ID}}\t{{.Label "com.docker.compose.service"}}'
        '\t{{.Label "com.docker.compose.oneoff"}}', stdout=subprocess.PIPE, text=True,
    )
    pulled_ids = {}
    changed = False
    for line in listing.stdout.splitlines():
        container, service, oneoff = line.split("\t")
        if oneoff.lower() == "true" or service not in images:
            continue
        image = images[service]
        if image not in pulled_ids:
            pulled_ids[image] = run("image", "inspect", "--format", "{{.Id}}", image,
                                    stdout=subprocess.PIPE, text=True).stdout.strip()
        deployed_id = run("container", "inspect", "--format", "{{.Image}}", container,
                          stdout=subprocess.PIPE, text=True).stdout.strip()
        if not deployed_id or not pulled_ids[image]:
            raise ValueError(f"Missing image ID for {project}/{service}")
        if deployed_id != pulled_ids[image]:
            changed = True
    return changed


def main():
    config = json.load(sys.stdin)
    images = {service: spec["image"] for service, spec in config["services"].items()
              if "image" in spec}

    def run(*command, **kwargs):
        return subprocess.run(["docker", *command], check=True, **kwargs)

    if images_changed(run, config["name"], images):
        print("yes")
    else:
        print("No image updates for deployed containers.", file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(str(exc))
