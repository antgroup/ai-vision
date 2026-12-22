# Mirror a release to Docker Hub

[简体中文](../zh-CN/dockerhub-mirror.md)

The manually triggered [Mirror release to Docker Hub](../../../.github/workflows/dockerhub-mirror.yml)
workflow copies one published product version. The initial/default selection
is **v0.7.1**. It does not enumerate historical versions, move `latest` or
Daily aliases, rebuild product images, or modify published Release assets.

## Setup and trigger

1. Create the Docker Hub account or organization and six **public** repositories:
   `all-in-one`, `frontend`, `backend`, `ingest-gateway`, `diagnosis`, and
   `data-backend`. The default namespace is `antaivision`.
2. In `antgroup/ai-vision`, configure Actions secrets `DOCKERHUB_USERNAME` and
   `DOCKERHUB_TOKEN`. Use a Docker Hub access token with read/write access to
   these repositories, not the account password. Keep credentials out of input
   fields, files and logs.
3. Merge the workflow into the default branch so GitHub exposes manual dispatch.
   In **Actions → Mirror release to Docker Hub → Run workflow**, select the
   reviewed ref, `release_tag=v0.7.1`, and the registered namespace.
4. Require the final `result` job to pass. A completed copy with a failed,
   cancelled or skipped smoke is not accepted. The version tags may already
   exist after a smoke failure; rerun the same version to repair missing blobs
   and repeat smoke. Different existing version bytes cause a hard failure.

The source GHCR packages remain product-owned. The workflow needs package write
permission only to import All-in-One from the exact published Release when its
GHCR image is absent. Configure the new GHCR `all-in-one` package for public
pulls if GHCR is offered to users. Account/repository creation, secret setup
and first publication are separate prerequisites; source checks do not create them.

## Copy and validation contract

The helper downloads and verifies the Release manifest, both All-in-One
manifests, the two Linux CLI archives, and helpers. The five service sources
come from that Release's immutable GHCR indexes, including the pinned
data-backend. OceanBase CE and seekdb stay at their separately pinned upstream
Docker Hub references.

All-in-One releases predating registry publication contain Docker archives.
The bootstrap imports their verified image bytes into GHCR, checks both config
identities and architectures against the Release, and assembles the two-platform
index. It reuses an existing version only if it matches the Release.

All six indexes are copied with checksum-pinned `regctl`, recursively including
platform manifests and OCI referrers. The source and destination index bytes
must match. Public Docker Hub readback checks the indexes, children and configs.
The `dockerhub-release` artifact retains the original metadata and `mirror.json`
with exact source/target digests. Copy evidence explicitly says smoke is not run;
the separate smoke receipts and final job establish runtime acceptance.

Smoke jobs run after copying on separate runners. Hosted jobs have no registry
login. A custom distributed runner can have its own credentials or cached
content. The independent anonymous registry checks still run in the copy job.
Hosted Linux x64 distributed smoke uses the same [disk capacity check](dev-image-release.md#candidate-validation-and-publication)
as release artifact smoke.

- Distributed Linux amd64: the **released CLI**, five Docker Hub digest pins,
  and separately pinned OceanBase CE / seekdb. Checks include health, SQL and
  authentication, OTLP and native-memory readback, recast persistence and cleanup.
- All-in-One native Linux amd64 and arm64: pull the Docker Hub digest with the
  current installer, match it to the published config, then check signup,
  sample telemetry, native memory, diagnosis, shutdown and volume recreation.
  Registry receipts identify both the published source and the smoke checkout;
  they do not claim to requalify the Release's archive formats.

## User image-source choice

The deployment Skill in `ob-labs/ai-vision-skills` offers Docker Hub (default),
GHCR, and All-in-One offline archives. It passes `--image-source dockerhub`
by default for new installations. The standalone product installer keeps its
Release archive default and accepts `--image-source dockerhub|ghcr|archive`.
Use the updated bundled Skill installer for a v0.7.1 registry install.

For distributed installations, [image_source.py](../../../deploy/scripts/image_source.py)
derives both legacy and product-role variable aliases from the verified original
manifest, retaining every digest. Apply them to the private deployment config
and higher-priority image arguments. Keep the original provenance manifest,
datastore selection, credentials, state and history bounds. A missing mirror
must not silently switch sources or versions.

## Local checks

```sh
python3 -m unittest discover -s scripts/ci -p 'test_dockerhub_mirror.py'
python3 -m unittest discover -s deploy/all-in-one
python3 scripts/ci/dockerhub_mirror.py prepare --release-tag v0.7.1 --directory /tmp/aiv-release-check
python3 deploy/scripts/image_source.py --manifest /tmp/aiv-release-check/release-manifest.json --source dockerhub --check
```

`prepare` reads public Release assets and writes a new local directory. The
registry write commands are scoped to the official workflow. Local unit tests
use fixtures; successful source/metadata checks do not prove Docker Hub
publication or hosted runtime smoke. Keep actual run links and receipts with
the reviewed patch.
