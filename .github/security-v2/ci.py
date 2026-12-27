"""Offline Git policy checks. No checkout file is executed. Report categories only."""
import os
import re
import subprocess
import sys
from pathlib import Path

# Scope hints are used to route reviews, never as evidence of a passing test.
AREAS = [
    ("SQL", r"\b(sql|query|execute|select|insert|database|postgres|prisma)\b"),
    ("HTML / XSS", r"innerHTML|dangerouslySetInnerHTML|render_template|textContent|sanitize|<script"),
    ("CSRF", r"csrf|xsrf|sameSite|checkOrigin|form-action"),
    ("Outbound requests", r"fetch\(|axios|requests\.|urlopen|webpush|endpointPush"),
    ("CORS", r"cors|access-control-allow-origin"),
    ("Code execution", r"\beval\(|child_process|subprocess|execFile|shell\s*[:=]|new Function"),
    ("AI instructions", r"prompt|system_message|untrusted|chat\.completions|responses\.create"),
    ("Sessions", r"session|cookie|logout|httponly"),
    ("Credentials", r"api[_-]?key|token|password|secret|private_key"),
    ("Private APIs", r"/api/|middleware|requireAuth|requireUser|Depends\("),
    ("Allowed properties", r"req(?:uest)?\.body|allowedFields|assign\(|\.update\(|model_dump"),
    ("Webhook integrity", r"webhook|idempotenc|stripe-signature"),
    ("Private storage", r"bucket|storage|presigned|signedUrl|public-read"),
    ("Input", r"validate|validation|safeParse|schema|request\.json|testoLimitato"),
    ("Uploads", r"upload|multipart|formData|mimetype|content-type"),
    ("AI tools", r"tool_choice|tool_calls?|allowed_tools|function_call|agent\.run"),
    ("Roles", r"admin|permission|privileg|role|rbac"),
    ("Authentication", r"auth|login|signIn|verifyToken|secondFactor"),
    ("Tenant isolation", r"tenant|shopId|storeId|organi[sz]ationId|row level security"),
    ("Limits", r"rateLimit|quota|throttle|budget|limiti|consenti"),
    ("Recovery", r"backup|restore|ripristino|rollback"),
    ("Monitoring", r"audit|logger|monitor|alert"),
]
RULES = [(k, re.compile(p, re.I)) for k, p in AREAS]
# Explicitly forbidden deployment settings and credential formats.
DENY = {
    "private-key": r"-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----",
    "provider-secret": r"(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{36,255}|github_pat_[A-Za-z0-9_]{80,255}|sk_live_[A-Za-z0-9]{20,255}|AKIA[A-Z0-9]{16})(?![A-Za-z0-9])",
    "tls-disabled": r"""(?m)^\s*(?:export\s+)?(?:process\.env\.)?NODE_TLS_REJECT_UNAUTHORIZED\s*[:=]\s*['"]?0\b""",
    "public-storage": r"""(?im)^\s*['"]?(?:acl|x-amz-acl)['"]?\s*[:=]\s*['"]public-read(?:-write)?['"]""",
    "open-agent": r"""(?im)^\s*['"]?(?:allow_all_tools|auto_approve_all_tools|bypass_permissions)['"]?\s*[:=]\s*true\b""",
    "auth-disabled": r"""(?im)^\s*['"]?(?:disable_auth|auth_disabled|skip_authentication|disable_csrf|skip_webhook_verification)['"]?\s*[:=]\s*['"]?(?:true|1)\b""",
}
TEST = re.compile(r"(^|[./_-])(?:tests?|specs?|__tests__)(?:[./_-]|$)", re.I)
LOCKS = {"package-lock.json","pnpm-lock.yaml","yarn.lock","bun.lock","npm-shrinkwrap.json"}
IGNORE = {".png",".jpg",".jpeg",".webp",".gif",".avif",".mp4",".woff",".woff2",".ico",".ttf",".otf",".pdf",".mp3",".mov",".webm"}
MAX = 2 * 1024 * 1024

# Deployment configuration baseline. Enforce explicit unsafe switches only.
# These flags are neither universal nor a substitute for application tests.
SWITCHES = (
    ("allow_raw_sql", "allow_unsafe_queries"),
    ("disable_html_escaping", "allow_unsanitized_html"),
    ("disable_csrf", "csrf_exempt_all"),
    ("allow_private_network_requests", "allow_unrestricted_fetch"),
    ("cors_allow_all_origins", "allow_all_origins"),
    ("allow_arbitrary_code_execution", "allow_unsafe_eval"),
    ("trust_external_instructions", "allow_prompt_override"),
    ("disable_session_expiry", "disable_secure_cookies"),
    ("expose_secrets", "log_secrets"),
    ("allow_unauthenticated_api", "allow_anonymous_admin"),
    ("allow_mass_assignment", "allow_all_fields"),
    ("skip_webhook_verification", "disable_webhook_signature_verification"),
    ("allow_public_bucket", "allow_public_uploads"),
    ("disable_input_validation", "skip_schema_validation"),
    ("allow_all_file_types", "disable_upload_validation"),
    ("allow_all_tools", "auto_approve_all_tools", "bypass_permissions"),
    ("allow_privilege_escalation", "disable_authorization"),
    ("disable_auth", "auth_disabled", "skip_authentication"),
)
FLAG = re.compile(r"""(?im)^\s*['"]?([a-z][a-z0-9_]{2,70})['"]?\s*[:=]\s*['"]?(true|1|yes|on)['"]?\s*(?:[,;}]|#|//|$)""")
OPTIONS = {key: f"A{i:02}" for i,group in enumerate(SWITCHES,1) for key in group}

def policy(text):
    return {OPTIONS[m[1].lower()] for m in FLAG.finditer(text) if m[1].lower() in OPTIONS}

def self_test():
    if len(SWITCHES)!=18 or len(RULES)<18:
        raise ValueError
    for i,keys in enumerate(SWITCHES,1):
        for key in keys:
            if policy(key.upper()+"=true")!={f"A{i:02}"} or policy(key+"=false"):
                raise ValueError


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.DEVNULL)

def inspect(name, data, counts, errors):
    lower = name.lower()
    base = lower.rsplit("/", 1)[-1]
    if (re.fullmatch(r"\.env(?:\..*)?",base) and not base.endswith((".sample",".example",".template",".dist",".schema"))) or base in {"id_rsa","id_ed25519","credentials.json",".netrc",".pypirc"} or base.endswith((".p12",".pfx",".key",".dump")):
        errors.add("restricted-file")
    if data is None or b"\0" in data:
        return 0
    text = data.decode("utf8","replace")
    test = bool(TEST.search(lower))
    if not test:
        errors.update(policy(text))
    for k, pattern in DENY.items():
        if (k in ("private-key","provider-secret") or not test) and re.search(pattern,text):
            errors.add(k)
    if base in LOCKS or base.endswith((".md",".txt",".rst",".csv",".lock")):
        return 1
    for i, (_,pattern) in enumerate(RULES):
        if pattern.search(text):
            counts[i][int(test)] += 1
    return 1

def check():
    self_test()
    head = git("rev-parse","HEAD").decode().strip()
    if os.environ.get("GITHUB_SHA",head) != head:
        raise ValueError
    entries = git("ls-tree","-r","-l","-z","HEAD").split(b"\0")
    counts = [[0,0] for _ in RULES]
    errors, names, scanned, skipped = set(), set(), 0, 0
    sources = 0
    with subprocess.Popen(["git","cat-file","--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as reader:
        for record in entries:
            if not record:
                continue
            info, raw = record.split(b"\t",1)
            mode, kind, oid, size = info.split()
            name = raw.decode("utf8","replace")
            if mode not in (b"100644",b"100755"):
                skipped += 1
                continue
            names.add(name)
            if name in {".github/security-v2/ci.py",".github/workflows/security-v2.yml"}:
                continue
            data = None
            if int(size) <= MAX and Path(name).suffix.lower() not in IGNORE:
                reader.stdin.write(oid+b"\n")
                reader.stdin.flush()
                if reader.stdout.readline().split() != [oid,b"blob",size]:
                    raise ValueError
                data = reader.stdout.read(int(size))
                if len(data)!=int(size) or reader.stdout.read(1)!=b"\n":
                    raise ValueError
            local = set()
            got = inspect(name,data,counts,local)
            if local:
                print("Policy reference",oid.decode("ascii"),",".join(sorted(local)))
                errors.update(local)
            if got and not name.startswith(".github/") and Path(name).suffix.lower() in {
                ".js",".html",".py",".ts",".jsx",".tsx",".mjs",".css",".liquid",".vue",".go",
                ".java",".swift",".rb",".php",".dart",".rs",".ipynb",".sh",".cjs",".svelte",
                ".kt",".cs",".cpp",".c",".sql",".scala",".ex",".exs",".pl",".lua",".astro"
            } and data.strip():
                sources += 1
            scanned += got
            skipped += 1-got
        reader.stdin.close()
        if reader.wait()!=0:
            raise ValueError
    for required in sys.argv[1:]:
        if required not in names:
            errors.add("missing-required-file")
    lines = ["## Security 2.0 | repository policy",f"Revision {head}",f"Text files read {scanned} · skipped {skipped}",
             "Static review index only. Counts cannot verify runtime protections or test results.",
             "", "| Area | Source files | Test files |", "|---|---:|---:|"]
    for i,((area,_),(src,tests)) in enumerate(zip(RULES,counts),1):
        lines.append(f"| {i:02} {area} | {src} | {tests} |")
    if not sources:
        errors.add("no-readable-source")
    lines.append("18 configuration checks run. Review index above is informational.")
    lines.append("Policy violations: "+(", ".join(sorted(errors)) or "none detected within scope"))
    print("\n".join(lines))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"],"a",encoding="utf8") as out:
            print("\n".join(lines),file=out)
    return int(bool(errors))

if __name__=="__main__":
    try:
        sys.exit(check())
    except (OSError,ValueError,subprocess.SubprocessError):
        sys.exit("Repository check incomplete. Check revision and Git access.")
