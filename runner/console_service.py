"""Authenticated endpoints for the launcher's two consoles."""
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import Lock
from urllib.parse import urlsplit
import uuid
from runtime.private_files import write_private_json
from . import sessions
from .hermes_coding import CodingError, validate_profile
from .publisher import Publisher, discover_publisher, publisher_profile
from .subscription_transport import selected_model
from .subscriptions import PROVIDERS


WORKER_FIELDS = ("repository", "checkout", "revision", "container_engine", "verifier_image",
                 "check", "network", "model", "base_url", "verification")
WORKER_KEY_ENV = "FLYWHEEL_HERMES_PROFILE_KEY"
DEFAULT_MODEL_NETWORK = "flywheel-model"
LOCAL_WORKER_OWNER = "developer"
MISSING_PIN = "The pinned commit is missing from this checkout. Use current commit to update the pin, or fetch the pinned commit and try again."
NO_CURRENT_COMMIT = "This checkout has no current commit. Select a Git branch with a commit, or enter an existing commit SHA in Pinned commit."
HERMES_REPOSITORY = "nousresearch/hermes-agent"
# Verified upstream stable manifest for Linux amd64 and arm64.
DEFAULT_HERMES_IMAGE = (
    f"docker.io/{HERMES_REPOSITORY}@sha256:"
    "0baca7f8fc79c3cac0b06d3537e8d2e98b5ee1283f2d7d73a763d42cabfa579b"
)


class CheckoutError(CodingError):
    def __init__(self, message, reason=None):
        super().__init__(message)
        self.reason = reason


def official_hermes_image(image):
    reference = image.removeprefix("docker.io/")
    if reference == HERMES_REPOSITORY or reference.startswith((HERMES_REPOSITORY+":", HERMES_REPOSITORY+"@")):
        return "docker.io/" + reference
    return None


def default_engine():
    return "podman" if not shutil.which("docker") and shutil.which("podman") else "docker"


def connected_model(provider):
    try:
        return selected_model(provider)
    except (OSError, ValueError, AttributeError, TypeError, http.client.HTTPException):
        return ""


def repository_slug(origin):
    try:
        if "://" in origin:
            url = urlsplit(origin)
            path = url.path if url.scheme in ("http", "https", "ssh", "git") and url.hostname else ""
        else:
            scp = re.fullmatch(r"[^/\s:]+:([^\s]+)", origin)
            path = scp[1] if scp and not origin.startswith("file:") else ""
    except ValueError:
        return ""
    slug = path.strip("/").removesuffix(".git")
    return slug if re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", slug) else ""


def checkout_git(checkout, *args):
    try:
        return subprocess.check_output(["git", "-C", checkout, *args], stderr=subprocess.PIPE,
                                       text=True, timeout=5).rstrip("\r\n")
    except FileNotFoundError:
        raise CheckoutError("Install Git on the machine running Flywheel, then try again") from None
    except subprocess.TimeoutExpired:
        raise CheckoutError("Git did not respond in time. Make sure the checkout is accessible and try again") from None
    except subprocess.CalledProcessError as error:
        if "dubious ownership" in (error.stderr or ""):
            raise CheckoutError("Git does not trust this checkout's ownership. Open the checkout as its owner or review Git's safe.directory setting") from None
        raise
    except OSError:
        raise CheckoutError("Flywheel could not run Git. Check that Git and the checkout are accessible") from None


def checkout_commit(checkout, revision=""):
    if revision and not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise CheckoutError("Enter a full 40-character Git commit SHA")
    try:
        commit = checkout_git(checkout, "rev-parse", "--verify", (revision or "HEAD") + "^{commit}")
    except subprocess.CalledProcessError:
        if revision:
            raise CheckoutError(MISSING_PIN, "missing_pin") from None
        raise CheckoutError(NO_CURRENT_COMMIT, "missing_head") from None
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise CheckoutError("Choose a checkout with a SHA-1 Git commit")
    if revision and revision != commit:
        raise CheckoutError("Enter the commit SHA rather than a Git tag object")
    return commit


def ignore_activity(message):
    pass


class CodingConsole:
    def __init__(self, database, profile=None, publisher_config=None, *,
                 profile_file=None, publisher_file=None, active_settings=None, model_key_available=False, startup_error=""):
        self.path,self.profile,self.publisher,self.secret = database,profile,None,None
        self.profile_file = profile_file
        self.publisher_file = publisher_file
        self.publisher_load_error = ""
        self.active_settings = active_settings
        self.model_key_available = model_key_available
        self.startup_error = startup_error
        self.profile_lock = Lock()
        sessions.initialize(database)
        if publisher_config:
            cfg=publisher_profile(publisher_config,profile)
            if cfg.get("auth_method") != "pat" or "webhook_secret_env" in cfg:
                key = os.environ.get(cfg.get("webhook_secret_env", ""), "")
                if len(key) < 24:
                    raise ValueError("Configure a webhook signing secret of at least 24 characters")
                self.secret = key.encode()
            self.publisher=Publisher(database,profile,cfg,profile_file=self.profile_file)

        elif publisher_file and profile:
            try:
                cfg = self.saved_publisher()
                if cfg and cfg["repository"] == profile["repository"]:
                    self.secret = cfg.get("webhook_secret", "").encode() or None
                    self.publisher = Publisher(database, profile, cfg, profile_file=self.profile_file)
            except (ValueError, KeyError, OSError):
                self.publisher_load_error = "The saved connection could not be loaded. Reconnect GitHub publishing."

    def saved_publisher(self):
        if not self.publisher_file or not self.publisher_file.is_file():
            return {}
        cfg = json.loads(self.publisher_file.read_text(encoding="utf-8"))
        method = cfg.get("auth_method", "app") if isinstance(cfg, dict) else None
        credentials = {"app":("app_id","installation_id","private_key_pem"), "pat":("pat",)}
        if not isinstance(method, str) or method not in credentials or not all(cfg.get(k) for k in ("repository","base_branch",*credentials[method])):
            raise ValueError("Incomplete publisher connection")
        return cfg

    def publisher_route(self, method, body, user, local, intake=None):
        if user["role"] not in ("editor", "admin"):
            raise PermissionError("Only workflow authors can inspect publishing settings")
        editable = self.publisher_file and local and (user["id"] == LOCAL_WORKER_OWNER or user["role"] == "admin")
        if not editable:
            if method != "GET":
                raise PermissionError("Configure publishing in the local developer workspace")
            return dict(editable=False, active=bool(self.publisher))
        with self.profile_lock:
            repository = self.saved_settings().get("repository", "")
            matches = {key:c for key,c in (intake.local_profiles.items() if intake else [])
                       if c["provider"] == "github" and user["id"] in c["owners"]
                       and any(repo.lower() == repository.lower() for repo in c["resources"])}
            try:
                saved = self.saved_publisher()
            except (ValueError, OSError):
                saved = {}
                self.publisher_load_error = "The saved connection could not be loaded. Reconnect GitHub publishing."
            if method == "POST":
                if not isinstance(body, dict):
                    raise ValueError("Expected publishing settings")
                if body.get("action") == "disconnect":
                    self.publisher_file.unlink(missing_ok=True)
                    saved = {}
                elif body.get("action") == "connect":
                    if not repository or body.get("repository") != repository:
                        raise ValueError("Reopen publishing settings after saving the worker repository")
                    if "connection" in body:
                        key = body["connection"]
                        if not isinstance(key, str) or key not in matches:
                            raise PermissionError("Choose a GitHub connection that includes the worker repository")
                        connection = matches[key]
                        method_name = connection.get("auth_method", "pat")
                        credential = ({"pat":connection["token"]} if method_name == "pat" else
                                      {key:connection[key] for key in ("app_id","private_key_pem")})
                        body = {**body, **credential, "auth_method":method_name}
                    saved = discover_publisher(repository, body, saved)
                    self.publisher_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    write_private_json(self.publisher_file, saved)
                else:
                    raise ValueError("Choose a publishing action")
                self.publisher_load_error = ""
            elif method != "GET":
                raise ValueError("Unknown publishing action")
            active = self.publisher.cfg if self.publisher else {}
            choices = [{"id":key, "label":c["label"]} for key,c in matches.items()]
            return dict(editable=True, repository=repository, connections=choices,
                        manage_connections=bool(intake and intake.connection_file), auth_method=saved.get("auth_method", "app"), app_id=saved.get("app_id", ""),
                        target=saved.get("repository", ""), base_branch=saved.get("base_branch", ""),
                        branch_override=saved.get("branch_override", ""), webhooks=bool(saved.get("webhook_secret")),
                        active=bool(active), pending=active != saved, error=self.publisher_load_error)

    @staticmethod
    def run_check(cmd):
        try:
            return subprocess.run(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5).returncode==0
        except (OSError,subprocess.TimeoutExpired):
            return False

    def worker_checks(self, p, saved_key=False, *, preparing=False, report=ignore_activity):
        checks=[dict(label="Hermes coding profile",ready=bool(p),
                     detail=p["repository"] if p else "Open Configure worker from the Hermes workflow.")]
        if p:
            engine = p.get("container_engine","docker")
            for label,cmd,hint in [
                ("Container engine",[engine,"info"],engine),
                ("Pinned Git commit",["git","-C",p["checkout"],"cat-file","-e",p["revision"]+"^{commit}"],p["revision"]),
                ("Hermes image",[engine,"image","inspect",p["hermes_image"]],p["hermes_image"]),
                ("Verifier image",[engine,"image","inspect",p["verifier_image"]],p["verifier_image"]),
                ("Model network",[engine,"network","inspect",p["network"]],p["network"])]:
                if label=="Model network" and "subscription" in p:
                    continue
                report(f"Checking {label.lower()}")
                ready = self.run_check(cmd)
                on_save = False
                if label=="Pinned Git commit" and not ready:
                    hint = MISSING_PIN
                if label=="Verifier image" and p.get("verification")=="patch":
                    label = "Built-in patch check"
                    on_save = preparing and not ready
                    if ready:
                        hint = "Git runs in a separate container."
                    elif preparing:
                        hint = "Flywheel prepares the built-in verifier when you save."
                elif preparing and not ready:
                    if label=="Hermes image" and official_hermes_image(hint):
                        on_save = True
                        hint = f"Flywheel downloads the {label} when you save."
                    if label=="Model network" and hint==DEFAULT_MODEL_NETWORK:
                        on_save = True
                        hint = f"Flywheel creates {hint} when you save."
                check = dict(label=label,ready=ready,detail=hint)
                if on_save:
                    check["on_save"] = True
                checks.append(check)
            if "subscription" in p:
                sub = p["subscription"]
                report("Checking the model subscription")
                connected = connected_model(sub["provider"]) == p["model"]
                checks.append(dict(label=PROVIDERS[sub["provider"]], ready=connected,
                                   detail=f"Local worker for {sub['owner']} · {p['model']}"))
            else:
                checks.append(dict(label="Model configuration",ready=not p.get("key_env") or saved_key or bool(os.getenv(p["key_env"])),
                               detail=f"{p['model']} · connectivity is checked on the first run"))
        return checks

    def setup(self):
        checks = self.worker_checks(self.profile, self.model_key_available)
        ready = self.publisher and (self.publisher.cfg.get("auth_method") == "pat" or shutil.which("openssl"))
        checks.append(dict(label="GitHub publishing",optional=True,ready=bool(ready),
                           detail=("Draft PRs target "+self.publisher.cfg["base_branch"] if self.publisher else
                                   "Optional. Open GitHub publishing in the local Hermes coding workflow to connect GitHub.")))
        return {"checks":checks}

    def saved_settings(self):
        if self.profile_file and self.profile_file.exists():
            try:
                saved = json.loads(self.profile_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return {}
            return saved if isinstance(saved, dict) else {}
        return {}

    def profile_view(self, local):
        editable = bool(local and self.profile_file)
        saved = self.saved_settings() if editable else {}
        settings = {}
        connections = []
        if editable:
            connections = [dict(provider=provider, model=connected_model(provider)) for provider in PROVIDERS]
            settings = {
                "container_engine":default_engine(), "network":DEFAULT_MODEL_NETWORK,
                "verification":"custom" if saved else "patch",
                **{field:saved[field] for field in WORKER_FIELDS if field in saved},
            }
            if settings["verification"]=="patch":
                settings.pop("verifier_image", None)
                settings.pop("check", None)
        subscription = saved.get("subscription")
        source = subscription.get("provider") if isinstance(subscription, dict) else "endpoint" if saved else ""
        return {"editable":editable, "local_required":bool(self.profile_file and not local),
                "active":bool(self.profile), "pending":bool(saved and saved != self.active_settings),
                "settings":settings, "model_source":source, "connections":connections,
                "has_key":bool(saved.get("api_key")), "startup_error":self.startup_error if editable else ""}

    @staticmethod
    def checkout_path(value):
        if not isinstance(value, str) or not value.strip() or "\0" in value or len(value) > 4096:
            raise CheckoutError("Enter the absolute path to a Git checkout on this computer")
        path = Path(value.strip()).expanduser()
        if not path.is_absolute() or not path.is_dir():
            raise CheckoutError("Choose an existing checkout using its absolute path")
        return str(path.resolve())

    @staticmethod
    def inspect_checkout(checkout, revision=""):
        try:
            root = checkout_git(checkout,"rev-parse","--show-toplevel")
        except subprocess.CalledProcessError:
            raise CheckoutError("This folder does not contain a Git working tree. Use Browse folders to select the cloned project folder") from None
        try:
            repository = repository_slug(checkout_git(root,"config","--get","remote.origin.url"))
        except subprocess.CalledProcessError:
            repository = ""
        return dict(checkout=root, revision=checkout_commit(root, revision), repository=repository)

    def candidate_settings(self, body, saved, report=ignore_activity):
        report("Reading the Git checkout and pinned commit")
        fields = {}
        for name in WORKER_FIELDS:
            value = body.get(name, "")
            if not isinstance(value, str) or "\0" in value or len(value) > 4096:
                raise CodingError("Enter valid worker settings")
            fields[name] = value.strip()
        fields["checkout"] = self.checkout_path(fields["checkout"])
        detected = self.inspect_checkout(fields["checkout"], fields["revision"])
        fields.update(checkout=detected["checkout"], revision=detected["revision"],
                      repository=fields["repository"] or detected["repository"])
        if not fields["repository"]:
            raise CheckoutError("Enter the repository name as owner/repository")
        fields["container_engine"] = fields["container_engine"] or saved.get("container_engine") or default_engine()
        fields["network"] = fields["network"] or saved.get("network") or DEFAULT_MODEL_NETWORK
        fields["verification"] = fields["verification"] or saved.get("verification") or (
            "custom" if fields["verifier_image"] or fields["check"] or saved else "patch"
        )
        if fields["verification"] == "patch":
            fields["verifier_image"] = DEFAULT_HERMES_IMAGE
        saved_image = saved.get("hermes_image")
        if not isinstance(saved_image, str) or not saved_image.strip():
            saved_image = DEFAULT_HERMES_IMAGE
        fields["hermes_image"] = official_hermes_image(saved_image) or saved_image
        report("Validating the model and worker settings")
        source = body.get("model_source", "endpoint")
        if isinstance(source, str) and source in PROVIDERS:
            model = connected_model(source)
            if not model:
                if source=="copilot-cli":
                    raise CodingError("Start Flywheel with --copilot-cli, then refresh connections")
                raise CodingError("Connect this subscription in VS Code, or run scripts/setup.py --model chatgpt "
                                  "on a machine without one, then check the connection again")
            for field in ("base_url", "network"):
                fields.pop(field)
            fields.update(model=model, subscription=dict(provider=source, owner=LOCAL_WORKER_OWNER))
            return validate_profile(fields, self.profile_file.parent)
        if source != "endpoint":
            raise CodingError("Choose a model source")
        settings = validate_profile(fields, self.profile_file.parent)
        if body.get("use_key") is True:
            key = body.get("api_key", "")
            if not isinstance(key, str) or len(key) > 4096 or any(not 33 <= ord(char) <= 126 for char in key):
                raise CodingError("Enter a valid model API key")
            if not key and all(saved.get(field) == settings[field] for field in ("base_url", "network")):
                key = saved.get("api_key", "")
            if not key:
                raise CodingError("Enter an API key for this endpoint and model network")
            settings.update(api_key=key, key_env=WORKER_KEY_ENV)
        return settings

    def prepare_hermes_image(self, settings, report=ignore_activity):
        engine = settings["container_engine"]
        self.prepare_image(engine, settings["hermes_image"], "Hermes", report)
        if settings.get("verification")=="patch" and settings["verifier_image"]!=settings["hermes_image"]:
            self.prepare_image(engine,settings["verifier_image"],"verifier", report)

    def prepare_image(self, engine, image, name, report=ignore_activity):
        report(f"Looking for the {name} image in {engine}")
        inspect = [engine,"image","inspect",image]
        if self.run_check(inspect):
            return
        report(f"Checking that {engine} is running")
        if not self.run_check([engine,"info"]):
            raise CodingError("Start the selected container engine and save the worker again")
        source = official_hermes_image(image)
        if not source:
            raise CodingError(f"Load the configured {name} image in the selected engine and save again")
        report(f"Downloading the {name} image from Docker Hub")
        try:
            subprocess.run([engine,"pull",source], stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=900, check=True)
        except (OSError,subprocess.SubprocessError):
            raise CodingError(f"Could not download the {name} image from Docker Hub. Check registry access and save again.") from None
        report(f"Verifying the downloaded {name} image")
        if not self.run_check(inspect):
            raise CodingError(f"The downloaded {name} image is unavailable in the selected engine")

    def prepare_model_network(self, settings, report=ignore_activity):
        if settings["network"] != DEFAULT_MODEL_NETWORK:
            return
        engine = settings["container_engine"]
        report("Checking the model network")
        inspect = [engine,"network","inspect",DEFAULT_MODEL_NETWORK]
        if self.run_check(inspect):
            return
        report("Creating the model network")
        if not self.run_check([engine,"network","create","--driver","bridge",DEFAULT_MODEL_NETWORK]) and not self.run_check(inspect):
            raise CodingError("Could not create the Flywheel model network. Check the container engine and save again.")

    def profile_route(self, method, path, body, user, local, report=ignore_activity):
        if user["role"] not in ("editor","admin"):
            raise PermissionError("Only workflow authors can inspect worker configuration")
        can_edit = local and (user.get("id") == LOCAL_WORKER_OWNER or user["role"] == "admin")
        if method == "GET" and path == "/api/coding/profile":
            return self.profile_view(can_edit)
        if method != "POST":
            raise CodingError("Unknown worker configuration action")
        if not can_edit or not self.profile_file:
            raise PermissionError("Open the local workspace as its developer or operator to configure the worker")
        if not isinstance(body, dict):
            raise CodingError("Expected worker settings")
        if path == "/api/coding/profile/revision":
            checkout = self.checkout_path(body.get("checkout"))
            revision = body.get("revision")
            if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision):
                return self.inspect_checkout(checkout)
            try:
                info = self.inspect_checkout(checkout, revision)
            except CheckoutError as error:
                if error.reason != "missing_pin":
                    raise
                try:
                    info = self.inspect_checkout(checkout)
                except CheckoutError as current_error:
                    if current_error.reason != "missing_head":
                        raise
                    info = {}
                return dict(info, pinned_available=False, pin_message=MISSING_PIN)
            info["pinned_available"] = True
            return info
        if path in ("/api/coding/profile", "/api/coding/profile/check"):
            report("Waiting for access to the worker settings")
            with self.profile_lock:
                settings = self.candidate_settings(body, self.saved_settings(), report)
                if path == "/api/coding/profile":
                    self.prepare_hermes_image(settings, report)
                    self.prepare_model_network(settings, report)
                    if "subscription" in settings:
                        for field in ("base_url", "network"):
                            settings.pop(field)
                    report("Writing the worker profile")
                    write_private_json(self.profile_file, settings)
                    self.startup_error = ""
                    report("Refreshing worker settings")
                    return self.profile_view(local)
            return {"checks":self.worker_checks(settings, bool(settings.get("api_key")), preparing=True, report=report)}
        raise CodingError("Unknown worker configuration action")

    def route(self,method,path,body,user,*,local=False,intake=None):
        if path == "/api/coding/publisher":
            return self.publisher_route(method, body, user, local, intake)
        if path == "/api/coding/profile" or path.startswith("/api/coding/profile/"):
            return self.profile_route(method,path,body,user,local)
        if method=="GET" and path=="/api/coding/setup":
            if user["role"] not in ("editor","admin"):
                raise PermissionError("Only workflow authors can inspect setup")
            return self.setup()
        match=re.fullmatch(r"/api/coding/([a-f0-9-]{36})(?:/(followup|publish))?",path)
        if not match:
            raise ValueError("Unknown coding route")
        rid=str(uuid.UUID(match[1]))
        action=match[2]
        if method=="GET" and action is None:
            return sessions.view(self.path,rid,user,self.publisher is not None)
        if method=="POST" and action=="followup":
            return sessions.followup(self.path,rid,user,body["attempt"],body["text"])
        if method=="POST" and action=="publish" and self.publisher:
            return self.publisher.publish(rid,user,body["attempt"],body["digest"])
        raise ValueError("Coding action is unavailable")
