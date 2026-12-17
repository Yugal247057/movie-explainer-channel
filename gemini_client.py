import time
import requests
import config

BASE = "https://generativelanguage.googleapis.com/v1beta"
RETRY_CODES = {429, 500, 502, 503, 504}
SKIP_WORDS = ("image", "tts", "live", "audio", "embedding",
              "vision", "robotics", "computer", "imagen", "veo")


def _headers():
    return {
        "x-goog-api-key": config.GEMINI_API_KEY,
        "Content-Type": "application/json",
    }


def _find_backup_models():
    """Pehle config.GEMINI_FALLBACK_MODELS dekhta hai, nahi mila to Google se
    available flash models ki list khud nikalta hai."""
    manual = getattr(config, "GEMINI_FALLBACK_MODELS", None)
    if manual:
        return list(manual)
    try:
        r = requests.get(f"{BASE}/models?pageSize=200",
                         headers=_headers(), timeout=30)
        r.raise_for_status()
        found = []
        for m in r.json().get("models", []):
            name = m.get("name", "").replace("models/", "")
            methods = m.get("supportedGenerationMethods", [])
            if ("flash" in name
                    and "generateContent" in methods
                    and name != config.GEMINI_MODEL
                    and not any(w in name for w in SKIP_WORDS)):
                found.append(name)
        found.sort(reverse=True)
        return found[:3]
    except Exception as e:
        print(f"Could not list backup models: {e}")
        return []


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
