# Agent Control Mesh — secure starter blueprint

A local-first starter for a Windows desktop host, a browser/PWA dashboard, and an Android companion. The standalone backend can download Hugging Face models into an isolated worker. When launched inside Shared Canvas, the mobile page uses Shared Canvas's configured models, agent chat/tools, and thinking setting so laptop and phone stay on the same agent. It also provides telemetry, voice upload/transcription, a WebSocket task-mesh protocol, and an action-approval gate.

This is a runnable starter, not a production-hardened distributed inference engine. The mesh code registers and dispatches bounded tasks to trusted nodes; it does **not** combine separate devices' VRAM into one model. True tensor/pipeline parallel inference needs a compatible distributed runtime and model sharding implementation. It includes a mobile-first browser control page and an Android accessibility bridge skeleton; the Android folder is not yet a buildable Android Studio project.

## 1. Architecture, in steps

1. **Desktop host:** FastAPI owns the username/password accounts and sessions, per-user daily credit estimates, moderation, metrics, action approvals, and WebSocket connections. The public API never gives the model process the host's control token.
2. **Model worker:** a spawned process owns CUDA and the Transformers model. Hugging Face weights are fetched by `from_pretrained`; `trust_remote_code=False`; the selected repository must be on `HF_ALLOWED_MODELS`. STOP first signals cancellation, then terminates the worker if it does not stop promptly. The model reloads on the next request after a forced kill.
3. **Desktop/PWA client:** one responsive page displays telemetry, token history, chat, voice capture, pending action approvals, and STOP. It connects through one-use WebSocket tickets.
4. **Mobile companion:** one host account, created on the laptop, and any number of users who sign up with a username and password. A host-only Users page lists accounts, online status, estimated daily credits, and kick, timeout, ban, unban, and quota controls. User chats are saved per account. Users can use shared tools and add their own HTML tools, APIs and MCP servers, but cannot use the laptop's mouse, keyboard, host files, host memory, or anything the host hasn't shared. Model controls and the action-approval queue stay host-only. Android Accessibility is enabled manually by the device owner and executes only narrow allowlisted actions after approval.
5. **Mesh nodes:** mutually trusted nodes connect over WSS, advertise capability metadata, heartbeat, receive bounded tasks, and return results. `backend/mesh_node.py` is a reference peer that runs its own full allowlisted model for independent inference jobs. It does not receive arbitrary Python, shell commands, or control actions.
6. **Background operation:** the Shared Canvas `start.bat` launcher supervises both app servers. On Windows it asks the OS to stay awake while the launcher is running and temporarily sets the active power plan's lid-close action to “Do nothing”, both plugged in and on battery (`KEEP_AWAKE_ON_BATTERY=0` limits this to plugged in); the prior setting is restored when the launcher exits or its window closes, and at the next launch after a crash. Keep its terminal window open. The OS or device policy can refuse the change, so check the launcher message and Windows Power Options. This cannot prevent thermal throttling, battery drain, or firmware power-down. Keep ventilation clear.

### Scope and service targets

| Area | Starter target / limit |
|---|---|
| Deployment | One host/admin, multiple users; trusted LAN or HTTPS endpoint |
| Telemetry | 1-second broadcast cadence; CPU/RAM via `psutil`, NVIDIA GPU via NVML; temperatures are shown when the OS or driver exposes sensors |
| Chat | One active generation per host; 2,048-token hard cap in this starter |
| Stop | Cancel local chat and Whisper, cancel active mesh tasks, clear pending mobile grants, and terminate registered subprocess trees |
| Authorization | Every physical action is pending until a person approves that exact action; one-time grant, short expiry |
| Model size | No fixed model-size promise; fit depends on weights, KV cache, context, CUDA/runtime overhead, and other GPU use |
| Availability | Single host; if it sleeps or loses power, the service is unavailable |
| User quota | Estimated visible prompt/reply text credits per account; UTC daily reset; provider tokenizers are not interchangeable |

For a 6 GB GPU, 4-bit is usually the practical starting point, but it does not guarantee that a given model/context fits. 8-bit often leaves too little room on 6 GB cards. Start with a small instruct model and short context. Transformers/bitsandbytes exposes 4-bit and 8-bit loading, but actual support depends on OS, GPU architecture, driver, CUDA, PyTorch, and the selected model. [Transformers quantization](https://huggingface.co/docs/transformers/main_classes/quantization), [bitsandbytes install matrix](https://github.com/bitsandbytes-foundation/bitsandbytes/blob/main/docs/source/installation.mdx)

### Component and technology choices

| Component | Implementation | Reason / boundary |
|---|---|---|
| API/control plane | FastAPI + Pydantic + WebSockets | Local HTTP control and live telemetry/chat; one owner token in this starter |
| Model runtime | Transformers + Accelerate + bitsandbytes | Downloads directly from Hugging Face; only allowlisted IDs; 4/8-bit GPU loading |
| Isolation | Spawned Python worker process | CUDA/model memory is separate from API; terminate process on hard STOP |
| Telemetry | psutil + NVIDIA NVML bindings | CPU/RAM cross-platform; GPU metrics are NVIDIA-specific in this sample |
| Voice | faster-whisper in isolated persistent process; browser/Android speech synthesis for output | Optional install; voice worker can be killed independently |
| Mobile control | Android AccessibilityService + JSON over WSS | Explicit owner-enabled service; actions require per-action approval and narrow allowlists |
| Mesh | Authenticated WebSocket task protocol | Whole independent prompt offload; model sharding is a separate runtime integration |
| Desktop UI | Responsive HTML/CSS/JavaScript served by FastAPI | Browser/PWA dashboard; native installer packaging remains separate work |

### Growth and trade-offs

| Scale | Design response |
|---|---|
| One host + a few clients | One local inference worker, in-memory tickets/actions, one-second telemetry; the intended starter deployment. |
| Several active clients / nodes | Add per-device credentials and revocation, persistent audit/event storage, backpressure, request quotas, and a broker for worker events. Keep one generation per GPU until measured otherwise. |
| Multiple hosts / larger pool | Put a scheduler and durable queue behind the API; use explicit node health/capacity leases. Use a supported tensor/pipeline-parallel engine only if one model must span devices. |

Local inference avoids sending prompts to another service but consumes the host's VRAM and power. 4-bit reduces weight memory at some quality/runtime trade-off; CPU offload can make a model fit but may make token latency much worse. Full-model mesh replicas increase throughput for independent prompts but duplicate model memory. Tensor sharding can fit larger weights but adds communication latency and failure coupling.

### Component diagram

```mermaid
flowchart LR
  UI[Desktop / PWA dashboard] <-->|WSS + HTTPS| API[FastAPI control plane]
  PHONE[Android companion] <-->|WSS + HTTPS| API
  API --> AUTH[Owner auth + one-use WS tickets]
  API --> GATE[HITL action gate]
  GATE --> PHONE
  API --> TEL[psutil + NVML telemetry]
  API <--> SUP[Inference supervisor]
  SUP -->|IPC| WORKER[Isolated Transformers process]
  WORKER --> HF[Hugging Face Hub]
  API <-->|WSS tasks/results| NODES[Trusted mesh workers]
  API --> STOP[Global stop + subprocess registry]
```

### Main chat and action-approval flow

```mermaid
sequenceDiagram
  participant U as User
  participant C as Client
  participant A as FastAPI
  participant M as Model worker
  participant P as Phone bridge
  U->>C: Send prompt
  C->>A: WSS prompt
  A->>M: Start bounded generation
  M-->>A: Token events
  A-->>C: Token stream + telemetry
  M-->>A: Proposed structured action (future tool adapter)
  A->>P: Pending action preview only
  P->>U: Show exact action and target
  U->>P: Tap Allow / Deny
  P->>A: Approval decision for action id
  A->>P: One-time grant + allowlisted action
  P->>A: Result
```

### API surface

| Endpoint | Purpose |
|---|---|
| `GET /api/status` | Model/state and generation telemetry |
| `GET /api/models` | Configured Hugging Face allowlist |
| `POST /api/switch_model` or `/switch_model` | Stop/reload the isolated worker with an allowlisted model and 4/8-bit mode |
| `POST /api/stop` | Global emergency stop |
| `POST /api/ws-ticket` | Issue a single-use 30-second websocket ticket |
| `POST /api/actions/request` | Create a pending, allowlisted mobile action |
| `POST /api/actions/{id}/approve` | Approve the exact pending action and issue a one-time grant |
| `POST /api/actions/{id}/deny` | Deny a pending action |
| `GET /api/mobile/devices` | List connected phone IDs |
| `POST /api/voice/transcribe` | Optional local Whisper transcription for one recording |
| `GET /ws/telemetry?ticket=…` | Live metrics and generation state |
| `GET /ws/chat?ticket=…` | Text chat token stream; disconnect cancels generation |
| `GET /ws/mobile?ticket=…` | Paired mobile action approval and execution results |
| `GET /ws/mesh` | Node registration, heartbeat, bounded task/result protocol (node token required) |

## 2. Run locally

Use Python 3.11 or 3.12 and a PyTorch build matching your CUDA driver. The correct PyTorch wheel depends on the machine; install it from the official PyTorch selector before the remaining requirements. Then:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env: generate a long random CONTROL_TOKEN and set HF_ALLOWED_MODELS.
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

Generate the owner token with `python -c "import secrets; print(secrets.token_urlsafe(48))"` and paste it into `.env`. Set `MOBILE_PAIRING_KEY` to a different 12–128 character value you choose. Set a different random `MESH_NODE_TOKEN` if you will connect a mesh peer.

Open `http://127.0.0.1:8765`. When started through Shared Canvas, the launcher prints the phone URL. The first launch asks you to create the host account. Other people tap **Create account** and are always plain users; a sign-up can never become the host. To change the host's username or password, press **C** when `start.bat` offers it at launch, or double-click `change_host_login.bat`.

Passwords are stored as salted scrypt hashes in `control_mesh/data/users.sqlite3`, and the app never stores or logs them in plain text. Eight wrong passwords lock a visitor out for ten minutes. On plain `http://` at home, sign-ins cross your Wi-Fi unencrypted, so use it only on a network you trust and pick a password you don't use elsewhere.

To reach the server away from home, you can optionally add a Cloudflare Tunnel: create one in the Cloudflare dashboard pointing at `localhost:8765`, then set `CLOUDFLARE_TUNNEL_TOKEN` and `PUBLIC_URL` in `control_mesh/.env`. `start.bat` runs it from then on.

The host's **Users** page sets a daily estimated-credit limit for each user and can kick, time out, ban, or unban it. Credits are calculated from visible prompt/reply text (about one credit per four UTF-8 bytes) because model providers use different tokenizers. They reset at UTC midnight, and one reply can finish after crossing the displayed estimate; these are usage controls for a shared local service, not exact provider billing or a hard token-by-token generation cap.

Set `HF_ALLOWED_MODELS=Qwen/Qwen2.5-1.5B-Instruct` (or other reviewed repo IDs) as a comma-separated allowlist. The sample intentionally does not use `trust_remote_code=True`. For production, pin each model to a reviewed commit SHA, check its license, and control the Hugging Face cache directory. Gated models may require `HF_TOKEN` in the server environment; never put it in frontend code.

Optional local voice transcription runs in a separate persistent worker process. Global STOP terminates that worker during active transcription; the next voice request loads it again. Install the optional dependency:

```powershell
python -m pip install faster-whisper
```

The browser uses `MediaRecorder`, uploads a completed short recording to the local Whisper endpoint, and reads the response with the browser's installed speech synthesis voices. This starter transcribes utterances after recording rather than providing low-latency duplex audio. For real-time audio, add VAD + chunked ASR or WebRTC and preserve the same STOP and authorization controls.

## 3. Safety model

- Host authentication is required for model, thinking, moderation, and device-control routes. Users can chat, see telemetry, and use tools. Their turns only get their own canvas, files, APIs and MCP servers plus what the host shared, so they cannot use the host's computer, files, canvas, private memory or admin controls, and any other tool call a model writes is refused. An MCP server a user adds is still a program running on the host's PC with the host's Windows account (without the host's secret environment variables), so turn that off in Settings unless you trust everyone who can sign up. It defaults to off once a public address is configured.
- Quota accounting is approximate: prompts are reserved before dispatch, replies are estimated when complete, and rejected requests do not consume the prompt reserve. No external model provider's exact token count is available through the shared agent relay.
- The model does not receive `CONTROL_TOKEN`, mobile node credentials, or direct control endpoints as tools.
- Physical action payloads are schema-limited, bounded, and scoped to one paired mobile device. The phone must show and approve each action. Grants expire and are one-use.
- There is no default desktop mouse/keyboard adapter. To add one, implement it behind the same pending-action gate; never call OS automation directly from model output.
- `POST /api/stop` has no confirmation dialog. It cancels local and active mesh inference, clears pending mobile grants, and kills processes launched through the registry. The mesh peer stops cooperatively and exits with code 130 if generation does not stop within two seconds; supervise it with automatic restart. STOP kills the local model worker as a fallback for a CUDA hang.
- Android's `AccessibilityService` requires the user to enable it explicitly. Android documents this API for assistive uses and cautions against using it as a general app automation shortcut; review current Play policy before distribution. [Android AccessibilityService guide](https://developer.android.com/guide/topics/ui/accessibility/service)
- The launcher temporarily requests system-awake execution and changes only the active power plan's lid-close action. A force-kill or power loss leaves the plan on “Do nothing” until the next launch restores it from `backend/data/lid_restore.json`.

## 4. Mobile companion setup

Open the `android/` folder as an Android Studio project and add an AndroidX/OkHttp transport module. Pair over HTTPS using the owner token once, exchange it for a short-lived device ticket, then retain a per-device credential in Android Keystore. The service code in this starter demonstrates the Android-side allowlist; the app UI must render pending action details and make the user tap Allow before sending approval to the server. Do not silently enable Accessibility or execute pending requests in the background. Use `dispatchGesture` for tap/scroll only after approval, `ACTION_SET_TEXT` only on the currently focused editable node, and an explicit package allowlist for app launch. [Android gesture API](https://developer.android.com/guide/topics/ui/accessibility/service#perform-gestures)

## 5. Distributed-compute boundary

The supplied mesh protocol validates node identity, task types, and result correlation, and never evaluates received code. The included peer handles complete-model inference jobs; extend its allowlisted handlers for embeddings or transcription as needed. If the goal is one model split across multiple GPUs/devices, add a proven distributed inference runtime and define model revision, partitioning, transport, failure recovery, and per-node memory accounting. WebSockets only transport messages; they do not merge memory. Phone compute is generally best reserved for capture, local speech, or small on-device models.

To run the sample peer, install the same matching PyTorch/Transformers/CUDA stack on that laptop, set `MESH_HOST=wss://your-host`, `MESH_NODE_TOKEN` to the host mesh token, and `MESH_MODEL_ID` to a reviewed model, then run `python -m backend.mesh_node`. This peer hosts its own model and serves whole independent prompts; it is task offload, not a shard of the host's active conversation.

## 6. Background service

Package the Python entry point and any mesh peer as Windows services with a service wrapper such as WinSW or pywin32, configure automatic restart on crash/exit code 130, and use a dedicated non-admin account. Keep model downloads in an explicit cache directory and logs rotated. The normal `start.bat` launcher keeps the laptop awake and applies a temporary plugged-in lid policy. Do not disable thermal or battery protections.

## 7. Remaining production work

The included desktop dashboard is a responsive browser UI served by FastAPI; it is not yet packaged as a standalone Windows installer. This starter does not include a signed installer, database-backed audit log, enterprise identity, certificate provisioning, model license review, a finished Android Studio Gradle project, or actual tensor-parallel model sharding. The function `propose_mobile_action_from_agent` is the integration hook for an existing agent tool registry; the included basic chat path does not itself interpret model output as tool calls. Add durable audit records, rate limits, CSRF/origin checks for browser clients, per-device revocation, TLS certificate handling, resource quotas, and a reviewed desktop tool adapter before using it beyond a trusted private network.
