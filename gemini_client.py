import time
import requests
import config

BASE = "https://generativelanguage.googleapis.com/v1beta"
RETRY_CODES = {429, 500, 502, 503, 504}
# Sirf text likhne wale free models (upar wala pehle try hoga)
BACKUP_MODELS = [
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
]


def _headers():
    return {
        "x-goog-api-key": config.GEMINI_API_KEY,
        "Content-Type": "application/json",
    }


def _find_backup_models():
    """config.GEMINI_FALLBACK_MODELS ho to wahi, warna upar wali list."""
    models = getattr(config, "GEMINI_FALLBACK_MODELS", None) or BACKUP_MODELS
    return [m for m in models
            if m != config.GEMINI_MODEL and "omni" not in m]


def _call_model(model, body, retries):
    """Ek model ko retries ke saath try karta hai. Success pe text deta hai,
    fail pe exception raise karta hai."""
    url = f"{BASE}/models/{model}:generateContent"
    last_error = None
    for attempt in range(retries):
        try:
            r = requests.post(url, headers=_headers(), json=body, timeout=180)
            if r.status_code in RETRY_CODES:
                raise requests.HTTPError(
                    f"{r.status_code} Server busy/limit for {model}")
            r.raise_for_status()
            data = r.json()
            return data["candidates"][0]["content"]["parts"][0]["text"].strip()
        except requests.HTTPError as e:
            last_error = e
            print(f"[{model}] attempt {attempt + 1}/{retries} failed: {e}")
            code = getattr(getattr(e, "response", None), "status_code", None)
            # 400/403/404 jaisi galti baar-baar try karne se theek nahi hogi
            if code is not None and code not in RETRY_CODES:
                break
            time.sleep(min(10 * (2 ** attempt), 120))
        except Exception as e:
            last_error = e
            print(f"[{model}] attempt {attempt + 1}/{retries} failed: {e}")
            time.sleep(min(10 * (2 ** attempt), 120))
    raise RuntimeError(f"{model} failed: {last_error}")


def ask_gemini(prompt, json_mode=False, retries=6):
    body = {"contents": [{"parts": [{"text": prompt}]}]}
    if json_mode:
        body["generationConfig"] = {"responseMimeType": "application/json"}

    errors = []

    # 1) main model
    try:
        return _call_model(config.GEMINI_MODEL, body, retries)
    except Exception as e:
        errors.append(str(e))
        print(f"Main model failed, switching to backup models. ({e})")

    # 2) backup models (har ek ko 3 tries)
    for model in _find_backup_models():
        try:
            print(f"Trying backup model: {model}")
            return _call_model(model, body, 3)
        except Exception as e:
            errors.append(str(e))

    raise RuntimeError("Gemini failed on all models: " + " | ".join(errors))
