# Tool calls and consultant handoff

## Find the operational audit

Open **Audit Log → Tool calls** with the ITD or Governance Auditor role. The table shows the latest 200 invocations. **Download JSONL** exports up to 5,000 recent receipts. The decisions and access tabs still provide the clinical and authorisation records.

Each receipt records when the call completed, its tool and operation, the outcome, elapsed milliseconds and the available version information. The opaque case, workflow-run, execution, notification, delivery or attachment reference links the event to related records where applicable. CatBoost receipts carry the artifact SHA-256, its model version when loaded, and the installed library versions. Azure OpenAI receipts carry the SDK and configured API version, the model identifier where available, and HTTP status for provider rejection. Azure OpenAI model identifiers can be aliases.

The audit captures app-level invocations. SDK retries internal to a single invocation count as part of that call. It starts with the first execution after this version is installed. It keeps prompts, clinical inputs, file names and contents, phone numbers, message bodies, and credentials out of the operational receipts. The case reference remains pseudonymous and the export is restricted.

For local storage the web log is `ALTER_DATA_ROOT/processed/tool_calls.jsonl`, using the application's default data directory when `ALTER_DATA_ROOT` is unset. Governed deployments using the durable audit sink store the web receipts in the `tool_call` partition. The notification publisher and worker retain their receipts in the notification repository, and the audit view combines both streams. The notification stream uses the configured notification retention. Durable web reads use the configured audit lookback window. Storage failures are written to the relevant service log, and the web audit identifies a notification read failure or a web write gap observed since startup. Carrier acceptance and delivery reports have separate outcomes.

## Integrations supported by the software

| Integration | Use and configuration |
|---|---|
| CatBoost and the MTS rules | Run locally. Model versions are recorded from the loaded artifact and runtime. The MTS receipt includes the catalogue version and digest. |
| AutoGen with Azure OpenAI | Explains saved decision evidence when Azure OpenAI is configured and the current data profile permits cloud processing. It uses the configured endpoint, deployment, key and API version. |
| Azure Service Bus and the notification worker | Dispatch staff alert work when SMS publishing is enabled. In-app workflow alerts are available without an SMS provider. |
| Azure Communication Services SMS or Infobip | Choose the supported transport in the notification worker. The default `SMS_TRANSPORT=acs` uses Azure Communication Services and can use Infobip through Messaging Connect when configured. `SMS_TRANSPORT=infobip_direct` uses Infobip SMS directly. The app setting `SMS_PUBLISH_ENABLED` and worker setting `SMS_ENABLED` control publication and dispatch. The existing worker supports an allowlisted test recipient and case set. |
| Weights & Biases | Optional governance metrics logging behind audit permissions and existing cloud-processing settings. |

These are software integrations. The pilot team must confirm the approved providers, deployment, recipient policy and data-processing scope with the hospital. Azure Communication Services provisions SMS senders by market and subscription. [Microsoft SMS documentation](https://learn.microsoft.com/en-us/azure/communication-services/concepts/sms/concepts)

## Attach a scan or report

1. As the Triage Nurse, open **Record test results or supporting information**, choose a supported image, DICOM file or PDF, then save the observations.
2. Escalate that case if consultant review is needed. The ED Consultant opens the active case in **Escalations** and downloads the report under **Supporting files**.
3. Use **Audit Log → Tool calls** to trace the upload and verified download against the case. The handoff is tied to the case and the Consultant's access ends when the escalation closes.

Attachments use the existing case handoff and stay in the application. This workflow supports synthetic files during a local walkthrough or with verified staff sign-in on a hosted instance. Patient-data mode requires separate clinical file storage. This build serves staff. A hospital-approved patient intake could bind a patient submission to an encounter, route it to the Triage Nurse for review, and share it with a Consultant through an escalation. SMS can alert staff to sign in, with documents held in the approved clinical system. [HSE Healthmail](https://healthservice.hse.ie/staff/information-healthcare-workers/healthmail/)
