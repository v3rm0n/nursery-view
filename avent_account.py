"""Account sign-in through the pinned AventProxy client."""
import asyncio
import ssl

import aiohttp
import certifi

from api import PhilipsAventAPI, TuyaAPIError
from const import DPS_TEMPERATURE, TUYA_APP_KEY, TUYA_PACKAGE_NAME, TUYA_SIGNING_KEY
from payload import build_bridge_config
from region import api_host, api_url_for_host, hosts_from_domain, is_wrong_data_center, login_candidates


def session():
    tls = ssl.create_default_context(cafile=certifi.where())
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=tls),
                                 timeout=aiohttp.ClientTimeout(total=20))


async def submit(api, method, email, password, **kwargs):
    challenge = await api.get_rsa_token(email)
    encrypted = api.encrypt_password(password, challenge["pbKey"])
    return await method(email, encrypted, challenge["token"], **kwargs)


async def request_code(email, password, country):
    async with session() as http:
        for center, calling in login_candidates(country):
            host = api_host(center)
            api = PhilipsAventAPI(http, api_url=api_url_for_host(host), country_code=calling)
            try:
                try:
                    await submit(api, api.login_password, email, password)
                except TuyaAPIError as error:
                    if error.code != "MFA_NEED_SEND_CODE":
                        raise
                await submit(api, api.trigger_mfa, email, password)
                return host, calling, api.device_id
            except TuyaAPIError as error:
                if not is_wrong_data_center(error.code):
                    raise
        raise ValueError("Check that the country matches your Baby Monitor+ account.")


async def verify(email, password, code, challenge):
    host, calling, device_id = challenge
    async with session() as http:
        api = PhilipsAventAPI(http, api_url=api_url_for_host(host), country_code=calling,
                              device_id=device_id)
        result = await submit(api, api.login_password, email, password, mfa_code=code)
        api.sid = result["sid"]
        host = hosts_from_domain(result.get("domain")).get("api_host", host)
        api.api_url = api_url_for_host(host)
        cameras = await api.discover_cameras()
        config = build_bridge_config(
            signing_key=TUYA_SIGNING_KEY, sid=api.sid, ecode=result.get("ecode", ""),
            partner=result.get("partnerIdentity", ""), app_key=TUYA_APP_KEY,
            device_id=device_id, package_name=TUYA_PACKAGE_NAME, api_host=host,
            uid=result["uid"], bridge_port=0, cameras=cameras, lan_streaming=False)
        config["cameras"] = [c for c in config["cameras"] if c["camera_id"]]
        if not config["cameras"]:
            raise ValueError("No cameras appeared in this Baby Monitor+ account.")
        return config


async def read_temperature(config, camera_id):
    async with session() as http:
        api = PhilipsAventAPI(http, sid=config["sid"], device_id=config["device_id"],
                              api_url=api_url_for_host(config["api_host"]))
        device = await asyncio.wait_for(api.get_device(camera_id), timeout=5)
        raw = device.get("dps", {}).get(DPS_TEMPERATURE)
        if type(raw) is int:
            return raw / 100.0
