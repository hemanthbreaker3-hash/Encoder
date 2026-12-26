import asyncio
import datetime

import motor.motor_asyncio

try:
    import certifi
except Exception:
    certifi = None


class Database:

    def __init__(self, uri, database_name):
        self._uri = uri
        self._database_name = database_name
        self._client = None
        self._client_loop = None

    def _ensure_client(self):
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        if self._client is None or (running_loop is not None and self._client_loop is not running_loop):
            kwargs = {"serverSelectionTimeoutMS": 15000}
            if running_loop is not None:
                kwargs["io_loop"] = running_loop
            if certifi is not None and (
                self._uri.startswith("mongodb+srv://") or "tls=true" in self._uri.lower()
            ):
                kwargs["tlsCAFile"] = certifi.where()
            self._client = motor.motor_asyncio.AsyncIOMotorClient(self._uri, **kwargs)
            self._client_loop = running_loop
        return self._client

    @property
    def db(self):
        return self._ensure_client()[self._database_name]

    @property
    def col(self):
        return self.db.users

    @property
    def col2(self):
        return self.db.status

    async def ping(self):
        await self._ensure_client().admin.command("ping")

    def new_user(self, id):
        return dict(
            id=int(id),
            join_date=datetime.date.today().isoformat(),
            extensions="MKV",
            hevc=False,
            aspect=False,
            cabac=False,
            reframe="pass",
            tune=True,
            frame="source",
            audio="aac",
            sample="source",
            bitrate="source",
            bits=False,
            channels="source",
            drive=False,
            preset="sf",
            metadata=True,
            hardsub=False,
            watermark=False,
            subtitles=True,
            resolution="OG",
            upload_as_doc=False,
            crf=22,
            resize=False,
            thumbnail=None,
            motion_watermark=False,
            motion_opacity="50",
            user_metadata=None,
            user_watermark=None,
            user_caption=None,
            caption_bold=False,
            cm_hevc=True,
            cm_crf=28,
            cm_preset="vf",
            cm_resolution="OG",
            cm_bits=False,
            cm_extensions="MKV",
            cm_audio="aac",
            cm_bitrate="128",
            default_audio_lang=None,
        )

    async def add_user(self, id):
        uid = int(id)
        if not await self.is_user_exist(uid):
            user = self.new_user(uid)
            await self.col.insert_one(user)

    async def is_user_exist(self, id):
        user = await self.col.find_one({"id": int(id)})
        return bool(user)

    async def total_users_count(self):
        return await self.col.count_documents({})

    async def get_all_users(self):
        return self.col.find({})

    async def delete_user(self, user_id):
        await self.col.delete_many({"id": int(user_id)})

    async def _get_user(self, id):
        uid = int(id)
        user = await self.col.find_one({"id": uid})
        if not user:
            await self.add_user(uid)
            user = await self.col.find_one({"id": uid})
        return user

    # Upload As Doc
    async def set_upload_as_doc(self, id, upload_as_doc):
        await self.col.update_one({"id": int(id)}, {"$set": {"upload_as_doc": upload_as_doc}}, upsert=True)

    async def get_upload_as_doc(self, id):
        user = await self._get_user(id)
        return user.get("upload_as_doc", False)

    # Resize
    async def set_resize(self, id, resize):
        await self.col.update_one({"id": int(id)}, {"$set": {"resize": resize}}, upsert=True)

    async def get_resize(self, id):
        user = await self._get_user(id)
        return user.get("resize", False)

    # Frame
    async def set_frame(self, id, frame):
        await self.col.update_one({"id": int(id)}, {"$set": {"frame": frame}}, upsert=True)

    async def get_frame(self, id):
        user = await self._get_user(id)
        return user.get("frame", "source")

    # Resolution
    async def set_resolution(self, id, resolution):
        await self.col.update_one({"id": int(id)}, {"$set": {"resolution": resolution}}, upsert=True)

    async def get_resolution(self, id):
        user = await self._get_user(id)
        return user.get("resolution", "OG")

    # Video Bits
    async def set_bits(self, id, bits):
        await self.col.update_one({"id": int(id)}, {"$set": {"bits": bits}}, upsert=True)

    async def get_bits(self, id):
        user = await self._get_user(id)
        return user.get("bits", False)

    # Copy Subtitles
    async def set_subtitles(self, id, subtitles):
        await self.col.update_one({"id": int(id)}, {"$set": {"subtitles": subtitles}}, upsert=True)

    async def get_subtitles(self, id):
        user = await self._get_user(id)
        return user.get("subtitles", True)

    # Sample Rate
    async def set_samplerate(self, id, sample):
        await self.col.update_one({"id": int(id)}, {"$set": {"sample": sample}}, upsert=True)

    async def get_samplerate(self, id):
        user = await self._get_user(id)
        return user.get("sample", "source")

    # Extensions
    async def set_extensions(self, id, extensions):
        await self.col.update_one({"id": int(id)}, {"$set": {"extensions": extensions}}, upsert=True)

    async def get_extensions(self, id):
        user = await self._get_user(id)
        return user.get("extensions", "MKV")

    # Bitrate
    async def set_bitrate(self, id, bitrate):
        await self.col.update_one({"id": int(id)}, {"$set": {"bitrate": bitrate}}, upsert=True)

    async def get_bitrate(self, id):
        user = await self._get_user(id)
        return str(user.get("bitrate", "source"))

    # Reframe
    async def set_reframe(self, id, reframe):
        await self.col.update_one({"id": int(id)}, {"$set": {"reframe": reframe}}, upsert=True)

    async def get_reframe(self, id):
        user = await self._get_user(id)
        return user.get("reframe", "pass")

    # Audio Codec
    async def set_audio(self, id, audio):
        await self.col.update_one({"id": int(id)}, {"$set": {"audio": audio}}, upsert=True)

    async def get_audio(self, id):
        user = await self._get_user(id)
        return user.get("audio", "aac")

    # Audio Channels
    async def set_channels(self, id, channels):
        await self.col.update_one({"id": int(id)}, {"$set": {"channels": channels}}, upsert=True)

    async def get_channels(self, id):
        user = await self._get_user(id)
        return user.get("channels", "source")

    # Metadata Watermark
    async def set_metadata_w(self, id, metadata):
        await self.col.update_one({"id": int(id)}, {"$set": {"metadata": metadata}}, upsert=True)

    async def get_metadata_w(self, id):
        user = await self._get_user(id)
        return user.get("metadata", True)

    # Static Watermark
    async def set_watermark(self, id, watermark):
        await self.col.update_one({"id": int(id)}, {"$set": {"watermark": watermark}}, upsert=True)

    async def get_watermark(self, id):
        user = await self._get_user(id)
        return user.get("watermark", False)

    # Motion Watermark
    async def set_motion_watermark(self, id, motion):
        await self.col.update_one({"id": int(id)}, {"$set": {"motion_watermark": motion}}, upsert=True)

    async def get_motion_watermark(self, id):
        user = await self._get_user(id)
        return user.get("motion_watermark", False)

    # Motion Opacity
    async def set_motion_opacity(self, id, opacity):
        await self.col.update_one({"id": int(id)}, {"$set": {"motion_opacity": opacity}}, upsert=True)

    async def get_motion_opacity(self, id):
        user = await self._get_user(id)
        return user.get("motion_opacity", "50")

    # Preset
    async def set_preset(self, id, preset):
        await self.col.update_one({"id": int(id)}, {"$set": {"preset": preset}}, upsert=True)

    async def get_preset(self, id):
        user = await self._get_user(id)
        return user.get("preset", "sf")

    # Hardsub
    async def set_hardsub(self, id, hardsub):
        await self.col.update_one({"id": int(id)}, {"$set": {"hardsub": hardsub}}, upsert=True)

    async def get_hardsub(self, id):
        user = await self._get_user(id)
        return user.get("hardsub", False)

    # HEVC
    async def set_hevc(self, id, hevc):
        await self.col.update_one({"id": int(id)}, {"$set": {"hevc": hevc}}, upsert=True)

    async def get_hevc(self, id):
        user = await self._get_user(id)
        return user.get("hevc", False)

    # Tune
    async def set_tune(self, id, tune):
        await self.col.update_one({"id": int(id)}, {"$set": {"tune": tune}}, upsert=True)

    async def get_tune(self, id):
        user = await self._get_user(id)
        return user.get("tune", True)

    # CABAC
    async def set_cabac(self, id, cabac):
        await self.col.update_one({"id": int(id)}, {"$set": {"cabac": cabac}}, upsert=True)

    async def get_cabac(self, id):
        user = await self._get_user(id)
        return user.get("cabac", False)

    # Aspect Ratio
    async def set_aspect(self, id, aspect):
        await self.col.update_one({"id": int(id)}, {"$set": {"aspect": aspect}}, upsert=True)

    async def get_aspect(self, id):
        user = await self._get_user(id)
        return user.get("aspect", False)

    # Google Drive
    async def set_drive(self, id, drive):
        await self.col.update_one({"id": int(id)}, {"$set": {"drive": drive}}, upsert=True)

    async def get_drive(self, id):
        user = await self._get_user(id)
        return user.get("drive", False)

    # CRF
    async def get_crf(self, id):
        user = await self._get_user(id)
        return user.get("crf", 22)

    async def set_crf(self, id, crf):
        await self.col.update_one({"id": int(id)}, {"$set": {"crf": crf}}, upsert=True)

    # Process Killed Status
    async def get_killed_status(self):
        status = await self.col2.find_one({"id": "killed"})
        if not status:
            await self.col2.insert_one({"id": "killed", "status": False})
            return False
        return status.get("status", False)

    async def set_killed_status(self, status):
        await self.col2.update_one({"id": "killed"}, {"$set": {"status": status}}, upsert=True)

    # Auth Chat
    async def get_chat(self):
        status = await self.col2.find_one({"id": "auth"})
        if not status:
            await self.col2.insert_one({"id": "auth", "chat": ""})
            return ""
        return status.get("chat", "")

    async def set_chat(self, chat):
        await self.col2.update_one({"id": "auth"}, {"$set": {"chat": chat}}, upsert=True)

    # Auth Sudo
    async def get_sudo(self):
        status = await self.col2.find_one({"id": "sudo"})
        if not status:
            await self.col2.insert_one({"id": "sudo", "sudo_": ""})
            return ""
        return status.get("sudo_", "")

    async def set_sudo(self, sudo):
        await self.col2.update_one({"id": "sudo"}, {"$set": {"sudo_": sudo}}, upsert=True)

    # Thumbnail
    async def set_thumbnail(self, id, thumbnail):
        await self.col.update_one({"id": int(id)}, {"$set": {"thumbnail": thumbnail}}, upsert=True)

    async def get_thumbnail(self, id):
        user = await self._get_user(id)
        return user.get("thumbnail", None)

    # === /panel Global Bot Settings ===

    # Dynamic Optional Log Channel
    async def get_log_channel(self):
        doc = await self.col2.find_one({"id": "panel_config"})
        if not doc:
            return None
        return doc.get("log_channel", None)

    async def set_log_channel(self, chat_id):
        val = int(chat_id) if chat_id is not None else None
        await self.col2.update_one(
            {"id": "panel_config"}, {"$set": {"log_channel": val}}, upsert=True
        )

    # Dump / Output Channels List
    async def get_channels_list(self):
        doc = await self.col2.find_one({"id": "panel_config"})
        if not doc:
            return []
        return doc.get("dump_channels", [])

    async def add_channel(self, chat_id: int, title: str = ""):
        channels = await self.get_channels_list()
        cid = int(chat_id)
        if not any(c.get("id") == cid for c in channels):
            channels.append({"id": cid, "title": title or str(cid)})
            await self.col2.update_one(
                {"id": "panel_config"}, {"$set": {"dump_channels": channels}}, upsert=True
            )
            return True
        return False

    async def remove_channel(self, chat_id: int):
        channels = await self.get_channels_list()
        cid = int(chat_id)
        new_list = [c for c in channels if c.get("id") != cid]
        changed = len(new_list) != len(channels)
        if changed:
            await self.col2.update_one(
                {"id": "panel_config"}, {"$set": {"dump_channels": new_list}}, upsert=True
            )
        return changed

    # Auto-Forward to Dump Channels Toggle
    async def get_auto_forward(self):
        doc = await self.col2.find_one({"id": "panel_config"})
        if not doc:
            return True
        return doc.get("auto_forward", True)

    async def set_auto_forward(self, enabled: bool):
        await self.col2.update_one(
            {"id": "panel_config"}, {"$set": {"auto_forward": bool(enabled)}}, upsert=True
        )

    # Public Mode Toggle (allow all users without /addchat)
    async def get_public_mode(self):
        doc = await self.col2.find_one({"id": "panel_config"})
        if not doc:
            return False
        return doc.get("public_mode", False)

    async def set_public_mode(self, enabled: bool):
        await self.col2.update_one(
            {"id": "panel_config"}, {"$set": {"public_mode": bool(enabled)}}, upsert=True
        )

    # Custom Global Metadata Tag
    async def get_custom_metadata(self):
        doc = await self.col2.find_one({"id": "panel_config"})
        if not doc:
            return None
        return doc.get("custom_metadata", None)

    async def set_custom_metadata(self, text):
        val = str(text).strip() if text else None
        await self.col2.update_one(
            {"id": "panel_config"}, {"$set": {"custom_metadata": val}}, upsert=True
        )

    # Custom Global Watermark Text
    async def get_custom_watermark(self):
        doc = await self.col2.find_one({"id": "panel_config"})
        if not doc:
            return None
        return doc.get("custom_watermark", None)

    async def set_custom_watermark(self, text):
        val = str(text).strip() if text else None
        await self.col2.update_one(
            {"id": "panel_config"}, {"$set": {"custom_watermark": val}}, upsert=True
        )

    # User Session String (for >2GB / up to 4GB cbgram uploads)
    async def get_session_string(self):
        doc = await self.col2.find_one({"id": "panel_config"})
        if not doc:
            return None
        val = doc.get("session_string", None)
        return str(val).strip() if val else None

    async def set_session_string(self, session_str):
        val = str(session_str).strip() if session_str else None
        await self.col2.update_one(
            {"id": "panel_config"}, {"$set": {"session_string": val}}, upsert=True
        )

    # Per-User Manual Metadata, Watermark & Caption
    async def set_user_metadata(self, id, text):
        val = str(text).strip() if text else None
        await self.col.update_one({"id": int(id)}, {"$set": {"user_metadata": val}}, upsert=True)

    async def get_user_metadata(self, id):
        user = await self._get_user(id)
        return user.get("user_metadata", None)

    async def set_user_watermark(self, id, text):
        val = str(text).strip() if text else None
        await self.col.update_one({"id": int(id)}, {"$set": {"user_watermark": val}}, upsert=True)

    async def get_user_watermark(self, id):
        user = await self._get_user(id)
        return user.get("user_watermark", None)

    async def set_user_caption(self, id, text):
        val = str(text).strip() if text else None
        await self.col.update_one({"id": int(id)}, {"$set": {"user_caption": val}}, upsert=True)

    async def set_caption_bold(self, id, caption_bold):
        await self.col.update_one({"id": int(id)}, {"$set": {"caption_bold": bool(caption_bold)}}, upsert=True)

    async def get_caption_bold(self, id):
        user = await self._get_user(id)
        return bool(user.get("caption_bold", False))

    async def get_user_caption(self, id):
        user = await self._get_user(id)
        return user.get("user_caption", None)

    # Full Per-User Settings Backup & Import (ALL 29 fields — zero skipped)
    BACKUP_FIELDS = (
        "extensions", "hevc", "aspect", "cabac", "reframe", "tune", "frame",
        "audio", "sample", "bitrate", "bits", "channels", "drive", "preset",
        "metadata", "hardsub", "watermark", "subtitles", "resolution",
        "upload_as_doc", "crf", "resize", "thumbnail", "motion_watermark",
        "motion_opacity", "user_metadata", "user_watermark", "user_caption",
        "caption_bold", "cm_hevc", "cm_crf", "cm_preset", "cm_resolution",
        "cm_bits", "cm_extensions", "cm_audio", "cm_bitrate",
        "default_audio_lang",
    )

    _BOOL_FIELDS = frozenset((
        "hevc", "aspect", "cabac", "tune", "bits", "drive", "metadata",
        "hardsub", "watermark", "subtitles", "upload_as_doc", "resize",
        "motion_watermark", "caption_bold", "cm_hevc", "cm_bits",
    ))

    _OPTIONAL_STR_FIELDS = frozenset((
        "thumbnail", "user_metadata", "user_watermark", "user_caption", "default_audio_lang",
    ))

    @staticmethod
    def _coerce_bool(val, default: bool) -> bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        if isinstance(val, str):
            low = val.strip().lower()
            if low in ("true", "1", "yes", "on", "enabled"):
                return True
            if low in ("false", "0", "no", "off", "disabled", ""):
                return False
        return bool(default)

    SENSITIVE_REDACTED_KEYS = frozenset({
        "session_string",
        "user_session",
        "session",
        "bot_token",
        "api_id",
        "api_hash",
        "database_url",
        "mongo_uri",
        "mongodb_uri",
        "password",
        "passwd",
        "secret",
        "access_token",
        "refresh_token",
        "token",
        "cookies",
        "cookie",
        "credentials",
        "auth_key",
    })

    @classmethod
    def _strip_sensitive_keys(cls, obj):
        if isinstance(obj, dict):
            return {
                k: cls._strip_sensitive_keys(v)
                for k, v in obj.items()
                if str(k).lower() not in cls.SENSITIVE_REDACTED_KEYS
            }
        if isinstance(obj, list):
            return [cls._strip_sensitive_keys(item) for item in obj]
        return obj

    async def export_user_settings(
        self,
        id,
        thumbnail_b64: str = None,
        thumbnail_ext: str = "jpg",
        include_panel: bool = False,
    ) -> dict:
        user = await self._get_user(id)
        defaults = self.new_user(id)
        settings_payload = {}
        for field in self.BACKUP_FIELDS:
            val = user.get(field, defaults.get(field))
            if field in self._BOOL_FIELDS:
                val = self._coerce_bool(val, defaults.get(field, False))
            elif field in ("crf", "cm_crf"):
                try:
                    val = max(0, min(51, int(val)))
                except Exception:
                    val = defaults["crf"]
            settings_payload[field] = val

        backup = {
            "brand": "ALONEKINGSTAR",
            "version": 2,
            "exported_at": datetime.datetime.utcnow().isoformat() + "Z",
            "total_fields": len(self.BACKUP_FIELDS),
            "settings": settings_payload,
            "thumbnail_data": (
                {
                    "encoding": "base64",
                    "ext": (thumbnail_ext or "jpg").lstrip("."),
                    "data": thumbnail_b64,
                }
                if thumbnail_b64
                else None
            ),
        }

        backup["security"] = {
            "credentials_excluded": True,
            "redacted": ["session_string", "bot_token", "api_id", "api_hash", "database_url", "tokens"],
        }

        if include_panel:
            # Strictly non-secret panel preferences only (NEVER export session_string or credentials)
            backup["panel_config"] = {
                "log_channel": await self.get_log_channel(),
                "dump_channels": await self.get_channels_list(),
                "auto_forward": await self.get_auto_forward(),
                "public_mode": await self.get_public_mode(),
                "custom_metadata": await self.get_custom_metadata(),
                "custom_watermark": await self.get_custom_watermark(),
                "auth_chats": await self.get_chat(),
                "sudo_users": await self.get_sudo(),
            }

        return self._strip_sensitive_keys(backup)

    async def import_user_settings(
        self,
        id,
        payload: dict,
        allow_panel: bool = False,
        resolved_thumbnail_id=None,
        has_resolved_thumbnail: bool = False,
    ) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("Invalid backup format: root must be a JSON object.")
        raw_settings = payload.get("settings", payload)
        if not isinstance(raw_settings, dict):
            raise ValueError("Invalid backup format: 'settings' must be a JSON object.")

        matched_keys = [f for f in self.BACKUP_FIELDS if f in raw_settings]
        if not matched_keys and not has_resolved_thumbnail:
            raise ValueError("No valid settings fields found in backup file.")

        defaults = self.new_user(id)
        updates = {}
        for field in self.BACKUP_FIELDS:
            if field in raw_settings:
                val = raw_settings[field]
                if field in self._BOOL_FIELDS:
                    val = self._coerce_bool(val, defaults.get(field, False))
                elif field in ("crf", "cm_crf"):
                    try:
                        val = max(0, min(51, int(val)))
                    except Exception:
                        val = defaults["crf"]
                elif field in self._OPTIONAL_STR_FIELDS:
                    if val is None:
                        val = None
                    else:
                        sval = str(val).strip()
                        val = sval if sval else None
                else:
                    if val is None or str(val).strip() == "":
                        val = defaults[field]
                    else:
                        val = str(val).strip()
                updates[field] = val
            else:
                updates[field] = defaults[field]

        if has_resolved_thumbnail:
            updates["thumbnail"] = resolved_thumbnail_id

        await self._get_user(id)
        await self.col.update_one({"id": int(id)}, {"$set": updates}, upsert=True)

        panel_restored = 0
        raw_panel = payload.get("panel_config")
        if allow_panel and isinstance(raw_panel, dict):
            if "log_channel" in raw_panel:
                lc = raw_panel["log_channel"]
                await self.set_log_channel(int(lc) if lc is not None and str(lc).strip() != "" else None)
                panel_restored += 1
            if "dump_channels" in raw_panel and isinstance(raw_panel["dump_channels"], list):
                cleaned_channels = []
                seen_ids = set()
                for ch in raw_panel["dump_channels"]:
                    if isinstance(ch, dict) and ch.get("id") is not None:
                        try:
                            cid = int(ch["id"])
                        except Exception:
                            continue
                        if cid not in seen_ids:
                            seen_ids.add(cid)
                            cleaned_channels.append({"id": cid, "title": str(ch.get("title") or cid)})
                await self.col2.update_one(
                    {"id": "panel_config"}, {"$set": {"dump_channels": cleaned_channels}}, upsert=True
                )
                panel_restored += 1
            if "auto_forward" in raw_panel:
                await self.set_auto_forward(self._coerce_bool(raw_panel["auto_forward"], True))
                panel_restored += 1
            if "public_mode" in raw_panel:
                await self.set_public_mode(self._coerce_bool(raw_panel["public_mode"], False))
                panel_restored += 1
            if "custom_metadata" in raw_panel:
                await self.set_custom_metadata(raw_panel["custom_metadata"])
                panel_restored += 1
            if "custom_watermark" in raw_panel:
                await self.set_custom_watermark(raw_panel["custom_watermark"])
                panel_restored += 1
            if "auth_chats" in raw_panel:
                await self.set_chat(str(raw_panel["auth_chats"] or ""))
                panel_restored += 1
            if "sudo_users" in raw_panel:
                await self.set_sudo(str(raw_panel["sudo_users"] or ""))
                panel_restored += 1
            # Security: NEVER import session_string or credentials from backup files

        return {
            "restored_count": len(updates),
            "total_fields": len(self.BACKUP_FIELDS),
            "thumbnail_restored": bool(updates.get("thumbnail")),
            "caption_bold": bool(updates.get("caption_bold")),
            "panel_restored": panel_restored,
        }

    # Dedicated Compress (-cm / /cm) Settings
    async def set_cm_hevc(self, id, cm_hevc):
        await self.col.update_one({"id": int(id)}, {"$set": {"cm_hevc": bool(cm_hevc)}}, upsert=True)

    async def get_cm_hevc(self, id):
        user = await self._get_user(id)
        return bool(user.get("cm_hevc", True))

    async def set_cm_crf(self, id, cm_crf):
        await self.col.update_one({"id": int(id)}, {"$set": {"cm_crf": int(cm_crf)}}, upsert=True)

    async def get_cm_crf(self, id):
        user = await self._get_user(id)
        return int(user.get("cm_crf", 28))

    async def set_cm_preset(self, id, cm_preset):
        await self.col.update_one({"id": int(id)}, {"$set": {"cm_preset": cm_preset}}, upsert=True)

    async def get_cm_preset(self, id):
        user = await self._get_user(id)
        return user.get("cm_preset", "vf")

    async def set_cm_resolution(self, id, cm_resolution):
        await self.col.update_one({"id": int(id)}, {"$set": {"cm_resolution": cm_resolution}}, upsert=True)

    async def get_cm_resolution(self, id):
        user = await self._get_user(id)
        return user.get("cm_resolution", "OG")

    async def set_cm_bits(self, id, cm_bits):
        await self.col.update_one({"id": int(id)}, {"$set": {"cm_bits": bool(cm_bits)}}, upsert=True)

    async def get_cm_bits(self, id):
        user = await self._get_user(id)
        return bool(user.get("cm_bits", False))

    async def set_cm_extensions(self, id, cm_extensions):
        await self.col.update_one({"id": int(id)}, {"$set": {"cm_extensions": cm_extensions}}, upsert=True)

    async def get_cm_extensions(self, id):
        user = await self._get_user(id)
        return user.get("cm_extensions", "MKV")

    async def set_cm_audio(self, id, cm_audio):
        await self.col.update_one({"id": int(id)}, {"$set": {"cm_audio": cm_audio}}, upsert=True)

    async def get_cm_audio(self, id):
        user = await self._get_user(id)
        return user.get("cm_audio", "aac")

    async def set_cm_bitrate(self, id, cm_bitrate):
        await self.col.update_one({"id": int(id)}, {"$set": {"cm_bitrate": cm_bitrate}}, upsert=True)

    async def get_cm_bitrate(self, id):
        user = await self._get_user(id)
        return str(user.get("cm_bitrate", "128"))

    async def set_default_audio_lang(self, id, lang):
        val = str(lang).strip().lower() if lang else None
        await self.col.update_one({"id": int(id)}, {"$set": {"default_audio_lang": val}}, upsert=True)

    async def get_default_audio_lang(self, id):
        user = await self._get_user(id)
        val = user.get("default_audio_lang", None)
        return str(val).strip().lower() if val else None
