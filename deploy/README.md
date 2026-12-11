# Cloud Run deployment

Healer runs a web service and an on-demand task worker. Cloud Tasks dispatches jobs.
Firestore stores job status, ownership, and progress. A dedicated private Cloud
Storage bucket stores shard outputs and final results.

Copy `cloud-run.env.example` to `cloud-run.env`, confirm the target project and
region, and fill in the IAP audience and ChemQuery integration settings. Run
`./deploy/deploy-cloud-run.sh` to provision and deploy. To deploy an image that
already passed staging, set `DEPLOY_IMAGE` to its Artifact Registry reference.
Keep the existing IAP-protected load balancer and hostname for production.

Healer makes a job inaccessible two hours after its last qualifying update.
Firestore TTL and the results bucket's two-day lifecycle delete data later.
The dedicated results bucket has soft delete disabled. Keep the lifecycle
policy scoped to that bucket.

Before promoting a new image, verify a standard job, sharded job, polling,
cancellation, and CSV download against private staging services and a separate
Cloud Tasks queue. Promote the worker before the web service. Monitor task
retries, failed or stalled jobs, status latency, and Firestore and bucket usage.
