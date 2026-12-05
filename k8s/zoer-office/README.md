# Zoer Office converter (Gotenberg + LibreOffice)

This overlay runs the LibreOffice converter that lets Zoer show Word-family files (DOC, DOCX, DOCM, DOT, DOTX, RTF, ODT) and presentations (PPT, PPTX, ODP) as PDF in plugin document previews, opened at a cited passage with the quote highlighted. The backend image has no LibreOffice, and source-only deploys cannot add apt packages, so conversion lives in this separate pod. It is applied independently of the Zoer application overlay (`k8s/zoer-local/overlay`).

- **Image:** `gotenberg/gotenberg:8.40.0-libreoffice`, pinned by its multi-arch index digest. This variant is built without Gotenberg's Chromium modules. The compressed amd64 image is about 430 MB; unpacked it is over 1 GB.
- **Network:** a ClusterIP Service `zoer-office:3000`. One NetworkPolicy admits only pods labelled `app: zoer-backend` on port 3000. A second denies **all** egress, including DNS, so LibreOffice cannot fetch remote images or links embedded in a document. There is no Ingress and Gotenberg has no authentication of its own.
- **Runtime:** runs as the image's non-root `gotenberg` user (uid/gid 1001), drops all capabilities, uses the RuntimeDefault seccomp profile and has no service-account token. `/tmp` is an `emptyDir` capped at 2 GiB. It requests 100m CPU and 512 MiB memory, with limits of 2 CPU and 2 GiB.
- **Gotenberg flags:**
  - `--api-timeout=110s` sits just under Zoer's 120-second client timeout.
  - `--api-body-limit=40MB` covers Zoer's 30 MiB source cap.
  - `downloadFrom`, webhooks and Prometheus collection are disabled.
  - LibreOffice starts with the pod and restarts after every 10 conversions.
  - `--libreoffice-max-queue-size=4` makes Gotenberg answer 503 rather than queue without bound. Zoer reports that as "busy" and itself runs at most two conversions at once.

## Apply

1. With the OTE kubeconfig selected, check node disk first (`df -h /` on the node; see the DiskPressure notes in Zoer's `docs/agent-development.md`), because the image is pulled from Docker Hub on first start.
2. `kubectl diff -k k8s/zoer-office`, then `kubectl apply -k k8s/zoer-office`.
3. `kubectl -n zoer rollout status deploy/zoer-office --timeout=5m`. The startup probe allows about 2 minutes for LibreOffice to start.
4. Check the pod from the backend, the only allowed client:
   `kubectl -n zoer exec deploy/zoer-backend -c backend -- curl -fsS http://zoer-office.zoer.svc.cluster.local:3000/health`
   A pod without the `app: zoer-backend` label must time out.
5. Turn the feature on in Zoer with the env patch below. That is a backend Deployment change and restarts the backend, so do it in a quiet window.

## Backend env patch

`backend-env-patch.yaml` is a strategic-merge patch for the `zoer-backend` Deployment. Add it to the `patches:` list in `k8s/zoer-local/overlay/kustomization.yaml`, or copy its `env` entry into the existing `zoer-backend` patch there. The only required setting is:

```yaml
- name: ZOER_OFFICE_CONVERTER_URL
  value: http://zoer-office.zoer.svc.cluster.local:3000
```

Optional settings and their defaults:
- `ZOER_OFFICE_CONVERTER_MAX_BYTES`: 30 MiB
- `ZOER_OFFICE_CONVERTER_TIMEOUT_MS`: 120000
- `ZOER_OFFICE_CONVERTER_CONCURRENCY`: 2 (1–2)
- `ZOER_OFFICE_RENDITION_CACHE_MAX_BYTES`: 2 GiB

Converted PDFs are cached by source SHA-256 under `DATA_DIR/document-renditions/pdf/` on the backend's data volume, with least-recently-used eviction past the cache budget. Without the variable, Zoer reports *No document converter is configured on this Zoer server* and plugins keep the text view. PDFs that were already converted are still served.

## Verify in Zoer

1. Open a BC Bid notice with a saved `.docx` in Procurement → notice → Documents. The file should show a **PDF / Text** toggle and open as PDF, saying "Converting to PDF…" on first open.
2. From Ask AI or the requirements, open a citation that points into a Word file. The PDF should open at the page that holds the quote, with the matching text highlighted, and the status line should name that page.
3. Check `kubectl -n zoer logs deploy/zoer-office` for the conversion. Opening the file again should be served from the cache, with no second conversion in the log.

## Update or roll back

Pick a new `8.x.y-libreoffice` tag and record its index digest (`docker buildx imagetools inspect gotenberg/gotenberg:<tag>` or the Docker Hub tag API). Then check the release notes for flag changes: unknown flags stop Gotenberg from starting. Replace the image line in `base.yaml`, then repeat the apply and verify steps. To roll back, restore the previous image line and apply again. To switch the feature off without removing the pod, remove `ZOER_OFFICE_CONVERTER_URL` from the backend.
