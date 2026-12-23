import hashlib
import hmac
import json
import logging
import os
import requests
from django.conf import settings

logger = logging.getLogger(__name__)

META_API_VERSION = "v19.0"
GRAPH_API_URL = f"https://graph.facebook.com/{META_API_VERSION}"
DEFAULT_TIMEOUT = 30
UPLOAD_TIMEOUT = 60

def get_meta_app_credentials():
    return {
        "client_id": os.environ.get("META_APP_ID"),
        "client_secret": os.environ.get("META_APP_SECRET"),
        "redirect_uri": os.environ.get("META_REDIRECT_URI", "http://localhost:5173/meta-connect")
    }

def generate_appsecret_proof(access_token):
    """Generates the HMAC-SHA256 appsecret_proof for Meta Graph API calls."""
    if not access_token or not isinstance(access_token, str):
        raise ValueError("A valid Meta access_token is required to generate appsecret_proof.")
    app_secret = os.environ.get("META_APP_SECRET")
    if not app_secret:
        raise ValueError("META_APP_SECRET is not configured in environment variables.")
    return hmac.new(
        app_secret.encode("utf-8"),
        msg=access_token.encode("utf-8"),
        digestmod=hashlib.sha256,
    ).hexdigest()

def _with_auth(access_token, params=None):
    """Adds access_token and appsecret_proof to request params/payload."""
    data = dict(params) if params else {}
    data["access_token"] = access_token
    data["appsecret_proof"] = generate_appsecret_proof(access_token)
    return data

def _error_response(message, error_type="MetaServiceError", code=None):
    """Returns a standardized Meta-compatible error dict."""
    err = {"message": message, "type": error_type}
    if code is not None:
        err["code"] = code
    return {"error": err}

def _meta_request(method, url, access_token=None, params=None, data=None, files=None, timeout=DEFAULT_TIMEOUT):
    """
    Executes a Meta Graph API request with appsecret_proof, timeout, and
    standardized error handling.
    """
    try:
        if access_token is not None:
            if method.upper() == "GET":
                params = _with_auth(access_token, params)
            else:
                data = _with_auth(access_token, data)

        response = requests.request(
            method=method.upper(),
            url=url,
            params=params,
            data=data,
            files=files,
            timeout=timeout,
        )
    except ValueError as e:
        logger.error("Meta API configuration/auth error for %s: %s", url, e)
        return _error_response(str(e), error_type="ConfigurationError")
    except requests.exceptions.Timeout:
        logger.error("Meta API request timed out: %s %s", method.upper(), url)
        return _error_response(f"Meta API request timed out after {timeout}s.", error_type="TimeoutError")
    except requests.exceptions.ConnectionError as e:
        logger.error("Meta API connection error for %s %s: %s", method.upper(), url, e)
        return _error_response("Unable to connect to Meta Graph API.", error_type="ConnectionError")
    except requests.exceptions.RequestException as e:
        logger.error("Meta API request failed for %s %s: %s", method.upper(), url, e)
        return _error_response(f"Meta API request failed: {e}", error_type="RequestError")

    try:
        payload = response.json()
    except ValueError:
        logger.error("Meta API returned non-JSON response (HTTP %s) for %s", response.status_code, url)
        return _error_response(
            f"Meta API returned invalid JSON (HTTP {response.status_code}).",
            error_type="InvalidResponseError",
            code=response.status_code,
        )

    if isinstance(payload, dict) and "error" in payload:
        err = payload["error"]
        err_msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        logger.warning("Meta API error (HTTP %s) on %s: %s", response.status_code, url, err_msg)
    elif response.status_code >= 400:
        logger.warning("Meta API HTTP %s on %s: %s", response.status_code, url, payload)
        return _error_response(
            f"Meta API request failed with HTTP {response.status_code}.",
            error_type="HTTPError",
            code=response.status_code,
        )

    return payload

def get_authorization_url():
    creds = get_meta_app_credentials()
    # Requesting scopes needed for publishing, instagram, messaging, and ads
    scopes = "pages_show_list,pages_read_engagement,pages_manage_posts,instagram_basic,instagram_content_publish,instagram_manage_comments,ads_management,ads_read,pages_manage_metadata,pages_messaging,instagram_manage_messages"
    
    url = f"https://www.facebook.com/{META_API_VERSION}/dialog/oauth"
    url += f"?client_id={creds['client_id']}"
    url += f"&redirect_uri={creds['redirect_uri']}"
    url += f"&scope={scopes}"
    return url

def exchange_code_for_token(code):
    """
    Exchanges the authorization code for a short-lived access token,
    and then immediately exchanges it for a long-lived access token.
    """
    creds = get_meta_app_credentials()
    if not creds["client_id"] or not creds["client_secret"]:
        raise Exception("META_APP_ID or META_APP_SECRET is not configured.")
    
    # 1. Get Short Lived Token
    token_url = f"{GRAPH_API_URL}/oauth/access_token"
    params = {
        "client_id": creds["client_id"],
        "redirect_uri": creds["redirect_uri"],
        "client_secret": creds["client_secret"],
        "code": code
    }
    
    data = _meta_request("GET", token_url, params=params)
    if "error" in data or not data.get("access_token"):
        err_msg = data.get("error", {}).get("message", data) if isinstance(data, dict) else data
        raise Exception(f"Failed to get token: {err_msg}")
        
    short_token = data["access_token"]
    
    # 2. Get Long Lived Token
    long_token_params = {
        "grant_type": "fb_exchange_token",
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
        "fb_exchange_token": short_token
    }
    
    long_data = _meta_request("GET", token_url, params=long_token_params)
    if "error" in long_data or not long_data.get("access_token"):
        logger.warning("Failed to exchange for long-lived token, falling back to short-lived token: %s", long_data)
        return short_token # Fallback to short token if exchange fails
        
    return long_data["access_token"]

def fetch_user_pages(access_token):
    """Fetches all Facebook Pages the user manages."""
    url = f"{GRAPH_API_URL}/me/accounts"
    data = _meta_request("GET", url, access_token=access_token, params={
        "fields": "id,name,access_token,instagram_business_account"
    })
    if 'error' in data:
        raise Exception(data['error'].get('message', str(data['error'])))
    return data.get('data', [])

def fetch_user_ad_accounts(access_token):
    """Fetches all Ad Accounts the user manages."""
    url = f"{GRAPH_API_URL}/me/adaccounts"
    data = _meta_request("GET", url, access_token=access_token, params={
        "fields": "id,name,account_id"
    })
    if 'error' in data:
        raise Exception(data['error'].get('message', str(data['error'])))
    return data.get('data', [])

def _get_page_access_token(page_id, user_access_token):
    """Helper to fetch the Page Access Token from a User Access Token."""
    token_url = f"{GRAPH_API_URL}/{page_id}"
    token_response = _meta_request("GET", token_url, access_token=user_access_token, params={"fields": "access_token"})
    if isinstance(token_response, dict) and "access_token" in token_response:
        return token_response["access_token"]
    return user_access_token

def subscribe_app_to_page(page_id, user_access_token):
    """Subscribes the Meta App to the Page to receive Webhooks."""
    page_access_token = _get_page_access_token(page_id, user_access_token)
    subscribe_url = f"{GRAPH_API_URL}/{page_id}/subscribed_apps"
    return _meta_request("POST", subscribe_url, access_token=page_access_token, data={
        "subscribed_fields": "feed"
    })

def publish_to_page(page_id, user_access_token, message, image_urls=None):
    """Publishes a text post, single image post, or multi-image carousel to a Facebook Page."""
    page_access_token = _get_page_access_token(page_id, user_access_token)

    if not image_urls:
        url = f"{GRAPH_API_URL}/{page_id}/feed"
        return _meta_request("POST", url, access_token=page_access_token, data={"message": message})
        
    if isinstance(image_urls, str):
        image_urls = [image_urls]

    if len(image_urls) == 1:
        is_video = image_urls[0].lower().split('?')[0].endswith(('.mp4', '.mov', '.webm'))
        if is_video:
            url = f"{GRAPH_API_URL}/{page_id}/videos"
            payload = {"file_url": image_urls[0], "description": message}
        else:
            url = f"{GRAPH_API_URL}/{page_id}/photos"
            payload = {"url": image_urls[0], "message": message}
        return _meta_request("POST", url, access_token=page_access_token, data=payload, timeout=UPLOAD_TIMEOUT)
        
    # Multi-image post (Carousel)
    attached_media = []
    for img_url in image_urls:
        upload_url = f"{GRAPH_API_URL}/{page_id}/photos"
        upload_res = _meta_request("POST", upload_url, access_token=page_access_token, data={
            "url": img_url,
            "published": "false"
        }, timeout=UPLOAD_TIMEOUT)
        if "id" in upload_res:
            attached_media.append({"media_fbid": upload_res["id"]})
            
    if not attached_media:
        return _error_response("Failed to upload images for carousel.")
        
    feed_url = f"{GRAPH_API_URL}/{page_id}/feed"
    return _meta_request("POST", feed_url, access_token=page_access_token, data={
        "message": message,
        "attached_media": json.dumps(attached_media)
    })

def publish_to_instagram(ig_user_id, access_token, image_url, caption):
    """Publishes a single image or video post to Instagram."""
    # 1. Create media container
    media_url_endpoint = f"{GRAPH_API_URL}/{ig_user_id}/media"
    is_video = image_url.lower().split('?')[0].endswith(('.mp4', '.mov', '.webm'))
    
    media_payload = {"caption": caption}
    if is_video:
        media_payload["video_url"] = image_url
        media_payload["media_type"] = "VIDEO"
    else:
        media_payload["image_url"] = image_url
        
    media_res = _meta_request("POST", media_url_endpoint, access_token=access_token, data=media_payload, timeout=UPLOAD_TIMEOUT)
    if "id" not in media_res:
        return media_res if "error" in media_res else {"error": media_res}
        
    creation_id = media_res["id"]
    
    # 2. Publish container
    publish_url = f"{GRAPH_API_URL}/{ig_user_id}/media_publish"
    return _meta_request("POST", publish_url, access_token=access_token, data={
        "creation_id": creation_id
    })

def send_comment_reply(comment_id, message, access_token, page_id=None, is_instagram=False):
    """Replies to a specific comment on Facebook or Instagram."""
    actual_token = _get_page_access_token(page_id, access_token) if page_id else access_token
    endpoint = "replies" if is_instagram else "comments"
    url = f"{GRAPH_API_URL}/{comment_id}/{endpoint}"
    return _meta_request("POST", url, access_token=actual_token, data={"message": message})

def create_ad_campaign(ad_account_id, name, access_token, objective="OUTCOME_ENGAGEMENT", status="PAUSED"):
    """Creates a basic ad campaign."""
    _clean_id = ad_account_id.replace('act_', '')
    url = f"{GRAPH_API_URL}/act_{_clean_id}/campaigns"
    return _meta_request("POST", url, access_token=access_token, data={
        "name": name,
        "objective": objective,
        "status": status,
        "special_ad_categories": "[]",
        "is_adset_budget_sharing_enabled": "false"
    })

def create_ad_set(ad_account_id, access_token, campaign_id, name, daily_budget, targeting=None, status="PAUSED"):
    """Creates an Ad Set within a campaign."""
    _clean_id = ad_account_id.replace('act_', '')
    url = f"{GRAPH_API_URL}/act_{_clean_id}/adsets"
    payload = {
        "name": name,
        "campaign_id": campaign_id,
        "daily_budget": int(daily_budget * 100), # Meta requires budget in cents
        "billing_event": "IMPRESSIONS",
        "optimization_goal": "REACH",
        "bid_amount": 100,
        "status": status
    }
    if targeting:
        payload["targeting"] = json.dumps(targeting)
    return _meta_request("POST", url, access_token=access_token, data=payload)

def upload_ad_video(ad_account_id, access_token, video_url):
    """Uploads a video to the ad account and returns its ID."""
    _clean_id = ad_account_id.replace('act_', '')
    url = f"{GRAPH_API_URL}/act_{_clean_id}/advideos"
    try:
        vid_resp = requests.get(video_url, timeout=UPLOAD_TIMEOUT)
        vid_resp.raise_for_status()
    except requests.exceptions.RequestException as e:
        logger.error("Failed to download ad video from %s: %s", video_url, e)
        return _error_response(f"Failed to download ad video: {e}", error_type="MediaDownloadError")

    files = {"source": ("video.mp4", vid_resp.content, "video/mp4")}
    return _meta_request("POST", url, access_token=access_token, files=files, timeout=UPLOAD_TIMEOUT)

def upload_ad_image(ad_account_id, access_token, image_url):
    """Uploads an image to the ad account and returns its hash."""
    _clean_id = ad_account_id.replace('act_', '')
    url = f"{GRAPH_API_URL}/act_{_clean_id}/adimages"
    try:
        img_resp = requests.get(image_url, timeout=UPLOAD_TIMEOUT)
        img_resp.raise_for_status()
    except requests.exceptions.RequestException as e:
        logger.error("Failed to download ad image from %s: %s", image_url, e)
        return _error_response(f"Failed to download ad image: {e}", error_type="MediaDownloadError")

    files = {"filename": ("image.jpg", img_resp.content, "image/jpeg")}
    return _meta_request("POST", url, access_token=access_token, files=files, timeout=UPLOAD_TIMEOUT)

def create_ad_creative(ad_account_id, access_token, page_id, message, link, image_hash=None, video_id=None, call_to_action_type="LEARN_MORE", video_thumbnail_url=None):
    """Creates an Ad Creative linked to a Facebook Page."""
    _clean_id = ad_account_id.replace('act_', '')
    url = f"{GRAPH_API_URL}/act_{_clean_id}/adcreatives"
    
    call_to_action = {
        "type": call_to_action_type,
        "value": {
            "link": link
        }
    }
    
    story_spec = {
        "page_id": page_id,
    }
    
    if video_id:
        video_data_spec = {
            "video_id": video_id,
            "call_to_action": call_to_action,
            "message": message
        }
        if image_hash:
            video_data_spec["image_hash"] = image_hash
        elif video_thumbnail_url:
            video_data_spec["image_url"] = video_thumbnail_url

        story_spec["video_data"] = video_data_spec
    elif image_hash:
        story_spec["link_data"] = {
            "image_hash": image_hash,
            "link": link,
            "message": message,
            "call_to_action": call_to_action
        }
        
    return _meta_request("POST", url, access_token=access_token, data={
        "name": f"Creative for {page_id}",
        "object_story_spec": json.dumps(story_spec)
    })

def create_ad(ad_account_id, access_token, adset_id, creative_id, name, status="PAUSED"):
    """Creates the final Ad."""
    _clean_id = ad_account_id.replace('act_', '')
    url = f"{GRAPH_API_URL}/act_{_clean_id}/ads"
    return _meta_request("POST", url, access_token=access_token, data={
        "name": name,
        "adset_id": adset_id,
        "creative": json.dumps({"creative_id": creative_id}),
        "status": status
    })

def get_ad_insights(ad_id, access_token, time_increment=None):
    """Pulls insights (spend, impressions, clicks, etc.) for a specific Ad."""
    url = f"{GRAPH_API_URL}/{ad_id}/insights"
    params = {
        "fields": "spend,impressions,clicks,cpc,ctr,reach,frequency,cpm,cpp,objective,inline_link_clicks,inline_post_engagement,cost_per_inline_link_click,cost_per_inline_post_engagement,actions,action_values,cost_per_action_type,conversion_rate_ranking,engagement_rate_ranking,quality_ranking"
    }
    if time_increment:
        params["time_increment"] = time_increment
    return _meta_request("GET", url, access_token=access_token, params=params)

def get_ad_details(ad_id, access_token):
    """Pulls status and effective_status for a specific Ad."""
    url = f"{GRAPH_API_URL}/{ad_id}"
    return _meta_request("GET", url, access_token=access_token, params={
        "fields": "status,effective_status,updated_time"
    })

def get_adset_details(adset_id, access_token):
    """Pulls budget, schedule, bid strategy, and attribution for an Ad Set."""
    url = f"{GRAPH_API_URL}/{adset_id}"
    return _meta_request("GET", url, access_token=access_token, params={
        "fields": "name,daily_budget,lifetime_budget,start_time,end_time,bid_strategy,attribution_spec"
    })


# ===== AUTO DM FUNCTIONS =====

def send_facebook_dm(recipient_id, message_text, page_id, user_access_token):
    """Sends a DM to a Facebook user via the Page's Conversations API."""
    page_access_token = _get_page_access_token(page_id, user_access_token)
    url = f"{GRAPH_API_URL}/{page_id}/messages"
    return _meta_request("POST", url, access_token=page_access_token, data={
        "recipient": json.dumps({"id": recipient_id}),
        "message": json.dumps({"text": message_text}),
        "messaging_type": "UPDATE"
    })


def send_instagram_dm(recipient_id, message_text, ig_user_id, user_access_token, page_id):
    """Sends a DM to an Instagram user via the Instagram Messaging API."""
    page_access_token = _get_page_access_token(page_id, user_access_token)
    url = f"{GRAPH_API_URL}/{ig_user_id}/messages"
    return _meta_request("POST", url, access_token=page_access_token, data={
        "recipient": json.dumps({"id": recipient_id}),
        "message": json.dumps({"text": message_text})
    })

def send_facebook_private_reply(comment_id, message_text, page_id, user_access_token):
    """Sends a private DM reply to a Facebook comment."""
    page_access_token = _get_page_access_token(page_id, user_access_token)
    url = f"{GRAPH_API_URL}/{page_id}/messages"
    return _meta_request("POST", url, access_token=page_access_token, data={
        "recipient": json.dumps({"comment_id": comment_id}),
        "message": json.dumps({"text": message_text}),
        "messaging_type": "UPDATE"
    })


def send_instagram_private_reply(comment_id, message_text, ig_user_id, user_access_token, page_id):
    """Sends a private DM reply to an Instagram comment."""
    page_access_token = _get_page_access_token(page_id, user_access_token)
    url = f"{GRAPH_API_URL}/{page_id}/messages"
    return _meta_request("POST", url, access_token=page_access_token, data={
        "recipient": json.dumps({"comment_id": comment_id}),
        "message": json.dumps({"text": message_text})
    })


def fetch_recent_media(ig_user_id, access_token, limit=10):
    """Fetches recent media (posts) from an Instagram Business account."""
    url = f"{GRAPH_API_URL}/{ig_user_id}/media"
    return _meta_request("GET", url, access_token=access_token, params={
        "fields": "id,caption,timestamp,like_count",
        "limit": limit
    })


def fetch_media_likes(media_id, access_token):
    """Fetches users who liked a specific Instagram media post."""
    url = f"{GRAPH_API_URL}/{media_id}/likes"
    return _meta_request("GET", url, access_token=access_token)


def fetch_post_details(post_id, access_token, platform="instagram"):
    """Fetches thumbnail and url for a specific post/media ID."""
    url = f"{GRAPH_API_URL}/{post_id}"
    if platform == "instagram":
        params = {"fields": "id,caption,media_url,thumbnail_url,permalink"}
    else:
        params = {"fields": "id,message,full_picture,permalink_url"}
    return _meta_request("GET", url, access_token=access_token, params=params)


