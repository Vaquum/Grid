# Production storage

The entire Grid deployment has a hard disk boundary. `/var/lib/grid.ext4`
is a fixed 199,000,000,000-byte sparse image mounted at `/srv/grid`. All
payloads stay inside, including the checkout, build intermediates, images,
volumes and logs. A 1 GB margin covers host filesystem bookkeeping and
small unit/configuration files. Other services retain their existing engine.
Grid has its own containerd process, namespace, socket and persistent root
under `/srv/grid/containerd`; it never uses the host's shared runtime root.
Docker launches this process in its pinned mount namespace so both see
the same overlay mounts. The unit stops both processes together.
Grid uses its own user-managed `grid0` bridge at `169.254.254.1/30`.
It never disables the default bridge: Docker's `bridge=none` deletes the
host's `docker0` even when used by a second daemon. IP forwarding and
iptables management are disabled for the Grid engine. Merged deployments
apply runtime configuration with root or noninteractive sudo, restore the
primary bridge and reattach its recorded veth endpoints without restarting
other services. Subsequent Grid starts only prepare `grid0`.
Grid's isolated data and execution roots follow Docker's
[multiple-daemon configuration](https://docs.docker.com/reference/cli/dockerd/#run-multiple-daemons).

At capacity, Linux refuses writes with ENOSPC. Runs may fail and need resuming
after space is freed. No automatic deletion or image growth occurs. Actual
allocated bytes grow with use; the backing host must still have free space.
Runtime temporary files use RAM; build temporary files use `/srv/grid/tmp`.
Docker logs rotate at 10 MB with three files.
Daemon logs also rotate at 10 MB with three compressed archives, checked
every minute; their state file and temporary rotation copies stay inside
the same cap. Provisioning requires Python 3 and logrotate on the host.
The mount starts at boot; its loss stops the engine. Startup checks the
exact loop device and size.

## Initial setup and migration

Run `sh deploy/provision-storage.sh` as root on the production Linux host.
It creates and enables the mount and separate Docker engine. Existing
images are never formatted or resized. An interrupted initial format needs
operator inspection; rerunning refuses to reformat an existing image.

For the existing deployment, stop `grid-grid-1` on the default engine before
copying its project volume. Preserve the running image using a streamed
`docker image save ... | docker --host unix:///run/grid-docker.sock image load`;
do not create an extra archive. Copy the checkout into `/srv/grid/checkout`,
create `grid_project` on the new engine, and copy the old volume using
`rsync -aHAX --numeric-ids`. Verify rsync reports no differences before
starting the copied checkout using the new engine and `--no-build`.
Check `/api/health` and the catalog before removing the stopped legacy Grid
container and volume. Keep only the capped copy after verification.
Replace `/opt/grid` with a symlink to `/srv/grid/checkout`.
Never prune the shared engine or delete unrelated volumes/images.

During migration, count temporary overlap toward 200 GB. The production
migration used `rsync --remove-source-files`: rsync verifies each transfer
before removing its source, limiting overlap to one file. Record a sorted
path/size inventory before transfer and compare it with the destination
afterward. Preserve the inventory if a transfer needs resuming. With
106.5 GB of data and a largest file of 38 GB, this stays below the ceiling.
Check this bound, image costs and filesystem overhead before migrating
another deployment. Do not make a full second copy if it would exceed
200 GB. There is no automatic rollback copy after per-file removal.

## Administration

```sh
/usr/local/libexec/grid-storage-check
df -B1 /srv/grid
du -B1 /var/lib/grid.ext4
DOCKER_HOST=unix:///run/grid-docker.sock docker system df
DOCKER_HOST=unix:///run/grid-docker.sock docker compose -f /srv/grid/checkout/docker-compose.yml ps
```

GitHub deployment pins the receiver's working directory before checking
its device, then writes to a relative checkout path. A lazy unmount leaves
the receiver on the capped filesystem. The runtime service also binds
the filesystem into its own mount namespace and checks inside that namespace
before executing. GitHub then uses only the isolated engine.
`DEPLOY_DIR` overrides must resolve to
`/srv/grid/checkout`. Never build deployment images on the shared engine.
Free space through deliberate cleanup of obsolete Grid data or unused Grid
images/cache, within the same engine.

`tools/check_storage.sh` runs as root only on disposable Linux CI runners.
It checks actual ENOSPC and rejects oversized images, missing mounts and
unrelated filesystems, using a small filesystem in a sparse device.

## Serving predictions

The optional `serving` Compose profile runs one scheduler from the same
image as Grid. Leave it disabled until cutover. It has no network access.
It shares `grid_project` at `/data` to read the activation list and update
cached sensors. Only the scheduler mounts the output for writing.

| Host directory | Scheduler mount | Access |
| --- | --- | --- |
| `GRID_ARROW_DIR` from the host checkout's `.env` | `/opt/arrow` | Read only |
| `/srv/grid/serving` | `/opt/conduit` | Read and write |

Use the absolute path to the plain directory backing Origo's
`tdw-control-plane_arrow` volume. Verify Origo #661 has landed and each
selected series has a readable `<series>/latest.arrow`. Never use Docker's
internal volume path. Compose does not create missing bind sources.
The default source is `/srv/origo/arrow`.

`deploy/provision-storage.sh` creates `/srv/grid/serving` on the verified
Grid filesystem, outside the project volume. UID 10001 owns it, with mode
0755. Readers need only read and traverse access. Output shares the
199 GB filesystem inside the 200 GB cap with images, runs and logs.
There is no separate reservation. Allow space for the published files
and a temporary replacement of the largest series. Check usage with
`du -sh /srv/grid/serving` and free space with `df -h /srv/grid`.

### Cutover from Furnace

1. Verify the bar source and the Nexus version inside Praxis. Pin and
   deploy Nexus `9fcfadd` (0.77.1, Vaquum/Nexus#125) or a release containing
   that fix before switching the mount. The earlier `9ef6500` pin can read
   a new prediction under the previous contract during a cohort switch.
   In `/srv/grid/checkout/.env`, set `GRID_ARROW_DIR=/srv/origo/arrow`.
   Leave the profile off. The deploy workflow preserves this file.
2. Stop Furnace's scheduler and disable its automatic restart. Confirm it
   has stopped before enabling Grid. Keep the old output for rollback.
3. In the same `.env`, set `COMPOSE_PROFILES=serving`. From the checkout,
   export `DOCKER_HOST=unix:///run/grid-docker.sock` and run
   `docker compose up -d --wait scheduler`. Run only one replica.
4. In Cohort, choose **Activate** for one made predictor per series, or use
   `grid_predictor_activate` with its name and a unique request ID. Confirm
   the selection with `grid_status`. Compare every intended series, mode
   and contract digest with `/srv/grid/serving/serving_manifest.json`.
   Check two successive publications. An empty manifest proves only that
   the scheduler is ticking. A failed series is omitted.
5. In Praxis #202, replace `furnace_conduit` with the read-only bind
   `/srv/grid/serving:/opt/conduit:ro` on the TDW host. Recreate the
   consumers and verify Nexus reads every series under the declared
   contract. Check for skipped ticks before retiring Furnace.

The scheduler publishes every minute. Its health probe fails when the
manifest is missing, malformed, future-dated or over 120 seconds old.
Inspect `docker compose logs scheduler` for failed refreshes. Docker
restarts an exited process. An unhealthy process may need an operator
restart after the cause is fixed.

To roll back, stop and remove the Grid scheduler with
`docker compose stop scheduler` and `docker compose rm -f scheduler`
before removing the profile from `.env`. Restore the previous Praxis
mount and restart Furnace only for compatible strategies. Confirm fresh
predictions before resuming trading.
