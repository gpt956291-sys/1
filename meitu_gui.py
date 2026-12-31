#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Ứng dụng GUI độc lập cho Windows: MeituTool v3 — Quản lý đa thiết bị ADB, chọn tài khoản Google,
xếp hạng & cache gói VIP/VIP+ xịn nhất, Hook trực tiếp luồng Mua gốc của Meitu kèm Auto-Watchdog.

Hỗ trợ LDPlayer, MuMu Player và điện thoại Android đã root.
"""
import datetime
import json
import lzma
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from tkinter import filedialog

import customtkinter as ctk

PKG = "com.mt.mtxx.mtxx"        # Meitu bản quốc tế
VENDING = "com.android.vending"   # CH Play
FRIDA_VERSION = "16.7.19"
FRIDA_REMOTE = "/data/local/tmp/frida-server"

# Danh sách gói mặc định đã xếp hạng sẵn từ xịn nhất đến ngắn hơn
DEFAULT_PRESETS = [
    ("com.meitu.mtxx.subscription.vip114", "freetrial",  "P1M", "⭐ [XỊN NHẤT · VIP+] 1 tháng miễn phí (vip114 · sau đó 1.399k/năm)"),
    ("com.meitu.mtxx.subscription.vip23",  "freetrial",  "P2M", "🔥 [LÂU NHẤT · VIP] 2 tháng miễn phí (vip23 · sau đó 359k/năm)"),
    ("com.meitu.mtxx.subscription.svip2",  "freetrial",  "P1W", "✨ [VIP+/SVIP · 7 ngày] Miễn phí 7 ngày (svip2 · sau đó 950k/tháng)"),
    ("com.meitu.mtxx.subscription.svip4",  "freetrial1", "P1W", "✨ [VIP+/SVIP · 7 ngày] Miễn phí 7 ngày (svip4 · sau đó 950k/năm)"),
    ("com.meitu.mtxx.subscription.vip67",  "freetrial",  "P1M", "📌 [VIP · 1 tháng] Miễn phí 1 tháng (vip67 · sau đó 359k/năm)"),
    ("com.meitu.mtxx.subscription.vip82",  "freetrial",  "P2W", "📌 [VIP · 2 tuần] Miễn phí 2 tuần (vip82 · sau đó 399k/năm)"),
    ("com.meitu.mtxx.subscription.vip86",  "freetrial",  "P1W", "📌 [VIP · 7 ngày] Miễn phí 7 ngày (vip86 · sau đó 340k/năm)"),
]

# Script Frida cho Meitu v3:
# - MODE "scan": quét danh sách vip1..250 + svip1..100 lọc các offer miễn phí
# - MODE "hook": chuẩn bị ProductDetails + offer miễn phí rồi hook trực tiếp BillingClientImpl.launchBillingFlow của Meitu
#   (giữ nguyên obfuscatedAccountId & obfuscatedProfileId của nick Meitu đang đăng nhập!)
# - MODE "launch": mở thẳng bảng thanh toán từ BillingClient (không cần bấm nút trong Meitu)
MEITU_FRIDA_JS = r'''
var MODE = "scan";      // "scan" | "hook" | "launch"
var SKUS = [];
var TARGET_SKU = "";
var TARGET_OFFER = "";
var OLD_TOKEN = "";
var REPLACE_MODE = 5;

var cachedPD = null;
var cachedOffer = null;
var hookInstalled = false;

function S(o) { send(o); }

function getActivity() {
  var found = null;
  try {
    var AT = Java.use("android.app.ActivityThread");
    var Activity = Java.use("android.app.Activity");
    var mActivities = AT.currentActivityThread().mActivities.value;
    if (mActivities) {
      var vals = mActivities.values().toArray();
      for (var i = 0; i < vals.length; i++) {
        var rec = vals[i];
        var f = rec.getClass().getDeclaredField("activity");
        f.setAccessible(true);
        var rawAct = f.get(rec);
        if (rawAct) {
          var a = Java.cast(rawAct, Activity);
          if (!a.isFinishing()) { found = a; break; }
        }
      }
    }
  } catch (e) { S({ ev: "act_err", m: String(e).slice(0, 120) }); }
  if (!found) {
    try {
      Java.choose("android.app.Activity", {
        onMatch: function (a) { try { if (!found && !a.isFinishing()) found = a; } catch (e) {} },
        onComplete: function () {}
      });
    } catch (e) {}
  }
  return found;
}

function buildBillingClient(ctx) {
  var BC = Java.use("com.android.billingclient.api.BillingClient");
  var PUL = Java.use("com.android.billingclient.api.PurchasesUpdatedListener");
  var Lst = Java.registerClass({
    name: "mt2.L" + Date.now() + Math.floor(Math.random() * 1000),
    implements: [PUL],
    methods: {
      onPurchasesUpdated: function (r, p) {
        S({ ev: "purchase_cb", code: r.getResponseCode(), msg: String(r.getDebugMessage() || "") });
      }
    }
  });
  var b = BC.newBuilder(ctx);
  b.setListener(Lst.$new());
  try {
    var PPP = Java.use("com.android.billingclient.api.PendingPurchasesParams");
    b.enablePendingPurchases(PPP.newBuilder().enableOneTimeProducts().build());
  } catch (e) {
    try { b.enablePendingPurchases(); } catch (e2) {}
  }
  return b.build();
}

function unpackList(raw) {
  if (!raw) return null;
  if (raw.size) return raw;
  if (raw.getProductDetailsList) return raw.getProductDetailsList();
  return null;
}

function makeFlowParams(pd, offer, accId, profId, oldTok, origSubUpdate) {
  var PDP = Java.use("com.android.billingclient.api.BillingFlowParams$ProductDetailsParams");
  var BFP = Java.use("com.android.billingclient.api.BillingFlowParams");
  var pdp = PDP.newBuilder().setProductDetails(pd).setOfferToken(String(offer.getOfferToken())).build();
  var list = Java.use("java.util.ArrayList").$new();
  list.add(pdp);
  var b = BFP.newBuilder().setProductDetailsParamsList(list);

  if (accId) {
    try { b.setObfuscatedAccountId(String(accId)); } catch (e) {}
  }
  if (profId) {
    try { b.setObfuscatedProfileId(String(profId)); } catch (e) {}
  }

  if (oldTok) {
    try {
      var SUP = Java.use("com.android.billingclient.api.BillingFlowParams$SubscriptionUpdateParams");
      var sb = SUP.newBuilder();
      var applied = false;
      try { sb = sb.setSubscriptionReplacementMode(REPLACE_MODE); applied = true; }
      catch (e1) {
        try { sb = sb.setReplaceProrationMode(REPLACE_MODE); applied = true; } catch (e2) {}
      }
      var sup = sb.setOldPurchaseToken(String(oldTok)).build();
      b = b.setSubscriptionUpdateParams(sup);
      S({ ev: "stack_applied", ok: applied, mode: REPLACE_MODE, old: String(oldTok).slice(0, 16) });
    } catch (e) { S({ ev: "stack_err", m: String(e).slice(0, 160) }); }
  } else if (origSubUpdate) {
    try { b.setSubscriptionUpdateParams(origSubUpdate); } catch (e) {}
  }
  return b.build();
}

function extractFlowMeta(origParams) {
  var accId = null, profId = null, origSub = null;
  try {
    var v1 = origParams.zzb ? origParams.zzb.value : null;
    if (v1 !== null && v1 !== undefined) {
      var s1 = String(v1);
      if (s1 && s1 !== "null") accId = s1;
    }
  } catch (e) {}
  try {
    var v2 = origParams.zzc ? origParams.zzc.value : null;
    if (v2 !== null && v2 !== undefined) {
      var s2 = String(v2);
      if (s2 && s2 !== "null") profId = s2;
    }
  } catch (e) {}
  try {
    var v3 = origParams.zzd ? origParams.zzd.value : null;
    if (v3) origSub = v3;
  } catch (e) {}

  if (!accId) {
    try {
      var fields = origParams.getClass().getDeclaredFields();
      var strs = [];
      for (var i = 0; i < fields.length; i++) {
        var f = fields[i];
        f.setAccessible(true);
        var tn = String(f.getType().getName());
        var val = f.get(origParams);
        if (!val) continue;
        if (tn === "java.lang.String") {
          var s = String(val);
          if (s.length > 0) strs.push(s);
        } else if (tn.indexOf("SubscriptionUpdateParams") !== -1 && !origSub) {
          origSub = val;
        }
      }
      if (strs.length >= 1) accId = strs[0];
      if (strs.length >= 2 && !profId) profId = strs[1];
    } catch (e) {}
  }
  return { accId: accId, profId: profId, origSub: origSub };
}

function installLaunchHook() {
  if (hookInstalled) return;
  hookInstalled = true;
  var BCI = Java.use("com.android.billingclient.api.BillingClientImpl");
  var ov = BCI.launchBillingFlow.overload("android.app.Activity", "com.android.billingclient.api.BillingFlowParams");
  ov.implementation = function (act, origParams) {
    try {
      if (cachedPD && cachedOffer) {
        var meta = extractFlowMeta(origParams);
        var accId = meta.accId, profId = meta.profId, origSub = meta.origSub;
        S({
          ev: "hook_intercepted",
          accId: accId ? String(accId) : "",
          profId: profId ? String(profId) : "",
          sku: TARGET_SKU,
          offerId: String(cachedOffer.getOfferId() || "")
        });
        var newParams = makeFlowParams(cachedPD, cachedOffer, accId, profId, OLD_TOKEN, origSub);
        var res = ov.call(this, act, newParams);
        S({ ev: "launched", code: res.getResponseCode(), msg: String(res.getDebugMessage() || ""), hooked: true });
        return res;
      }
    } catch (e) {
      S({ ev: "hook_err", m: String(e).slice(0, 200) });
    }
    return ov.call(this, act, origParams);
  };
  S({ ev: "hook_ready", sku: TARGET_SKU, offerId: String(cachedOffer ? (cachedOffer.getOfferId() || "") : "") });
}

function runAudit(client) {
  try {
    var QPP = Java.use("com.android.billingclient.api.QueryPurchasesParams");
    var PRL = Java.use("com.android.billingclient.api.PurchasesResponseListener");
    var P = Java.use("com.android.billingclient.api.Purchase");
    var AL = Java.registerClass({
      name: "mt2.A" + Date.now() + Math.floor(Math.random() * 1000),
      implements: [PRL],
      methods: {
        onQueryPurchasesResponse: function (res, list) {
          var out = [];
          try {
            if (res.getResponseCode() === 0 && list) {
              for (var i = 0; i < list.size(); i++) {
                var p = Java.cast(list.get(i), P);
                var prods = [];
                try {
                  var ps = p.getProducts();
                  for (var j = 0; j < ps.size(); j++) prods.push(String(ps.get(j)));
                } catch (e) {}
                var accId = "", profId = "";
                try {
                  var ids = p.getAccountIdentifiers();
                  if (ids) {
                    accId = String(ids.getObfuscatedAccountId() || "");
                    profId = String(ids.getObfuscatedProfileId() || "");
                  }
                } catch (e) {}
                out.push({
                  products: prods,
                  orderId: String(p.getOrderId() || ""),
                  state: p.getPurchaseState(),
                  ack: Boolean(p.isAcknowledged()),
                  renew: Boolean(p.isAutoRenewing()),
                  token: String(p.getPurchaseToken() || "").slice(0, 16),
                  accId: accId,
                  profId: profId
                });
              }
            }
          } catch (e) {
            S({ ev: "audit_err", m: String(e).slice(0, 200) });
          }
          try { client.endConnection(); } catch (e) {}
          S({ ev: "audit_done", code: res.getResponseCode(), msg: String(res.getDebugMessage() || ""), items: out });
        }
      }
    });
    client.queryPurchasesAsync(QPP.newBuilder().setProductType("subs").build(), AL.$new());
  } catch (e) {
    S({ ev: "audit_err", m: String(e).slice(0, 200) });
  }
}

function startWork() {
  Java.perform(function () {
    try {
      var ctx = Java.use("android.app.ActivityThread").currentApplication().getApplicationContext();
      var client = buildBillingClient(ctx);
      var SLL = Java.use("com.android.billingclient.api.BillingClientStateListener");
      var SL = Java.registerClass({
        name: "mt2.S" + Date.now() + Math.floor(Math.random() * 1000),
        implements: [SLL],
        methods: {
          onBillingSetupFinished: function (r) {
            S({ ev: "setup", code: r.getResponseCode(), msg: String(r.getDebugMessage() || "") });
            if (r.getResponseCode() !== 0) return;
            if (MODE === "audit") { runAudit(client); return; }
            runQuery(client);
          },
          onBillingServiceDisconnected: function () {}
        }
      });
      client.startConnection(SL.$new());
    } catch (e) {
      S({ ev: "boot_err", m: String(e).slice(0, 200) });
    }
  });
}

function runQuery(client) {
  try {
    var Prod = Java.use("com.android.billingclient.api.QueryProductDetailsParams$Product");
    var Params = Java.use("com.android.billingclient.api.QueryProductDetailsParams");
    var PDL = Java.use("com.android.billingclient.api.ProductDetailsResponseListener");
    var PD = Java.use("com.android.billingclient.api.ProductDetails");
    var SOD = Java.use("com.android.billingclient.api.ProductDetails$SubscriptionOfferDetails");
    var PP = Java.use("com.android.billingclient.api.ProductDetails$PricingPhase");

    var batches = [];
    var queryList = MODE === "scan" ? SKUS : [TARGET_SKU];
    for (var idx = 0; idx < queryList.length; idx += 60) {
      batches.push(queryList.slice(idx, idx + 60));
    }
    var pending = batches.length;
    var foundFree = [];
    var totalValid = 0;

    batches.forEach(function (chunk, bIdx) {
      var PL = Java.registerClass({
        name: "mt2.Q" + Date.now() + "_" + bIdx,
        implements: [PDL],
        methods: {
          onProductDetailsResponse: function (res, raw) {
            try {
              var list = unpackList(raw);
              if (res.getResponseCode() === 0 && list) {
                totalValid += list.size();
                if (MODE === "scan") {
                  for (var i = 0; i < list.size(); i++) {
                    var pd = Java.cast(list.get(i), PD);
                    var pid = String(pd.getProductId());
                    var title = String(pd.getTitle() || "");
                    var offs = pd.getSubscriptionOfferDetails();
                    if (!offs) continue;
                    for (var j = 0; j < offs.size(); j++) {
                      var o = Java.cast(offs.get(j), SOD);
                      var ph = o.getPricingPhases().getPricingPhaseList();
                      var first = Java.cast(ph.get(0), PP);
                      if (String(first.getPriceAmountMicros()) === "0") {
                        var nextFmt = ph.size() > 1 ? String(Java.cast(ph.get(1), PP).getFormattedPrice()) : "";
                        var nextPer = ph.size() > 1 ? String(Java.cast(ph.get(1), PP).getBillingPeriod()) : "";
                        foundFree.push({
                          sku: pid,
                          title: title,
                          offerId: String(o.getOfferId() || ""),
                          base: String(o.getBasePlanId() || ""),
                          per: String(first.getBillingPeriod()),
                          nextFmt: nextFmt,
                          nextPer: nextPer
                        });
                      }
                    }
                  }
                } else {
                  if (list.size() === 0) {
                    S({ ev: "no_trial", m: "Google Play không trả về SKU: " + TARGET_SKU });
                    return;
                  }
                  var pd2 = Java.cast(list.get(0), PD);
                  var offs2 = pd2.getSubscriptionOfferDetails();
                  if (!offs2 || offs2.size() === 0) {
                    S({ ev: "no_trial", m: "SKU không có offer nào" });
                    return;
                  }
                  var picked = null;
                  var seenOffers = [];
                  for (var j2 = 0; j2 < offs2.size(); j2++) {
                    var o2 = Java.cast(offs2.get(j2), SOD);
                    var oid2 = String(o2.getOfferId() || "");
                    var ph2 = o2.getPricingPhases().getPricingPhaseList();
                    var first2 = Java.cast(ph2.get(0), PP);
                    var micros2 = String(first2.getPriceAmountMicros());
                    var per2 = String(first2.getBillingPeriod());
                    var fmt2 = String(first2.getFormattedPrice());
                    seenOffers.push((oid2 || "base") + ":" + fmt2 + "/" + per2);
                    S({ ev: "offer", id: oid2, micros: micros2, fmt: fmt2, per: per2 });
                    if (micros2 === "0") {
                      if (!picked || (TARGET_OFFER && oid2 === TARGET_OFFER)) {
                        picked = o2;
                        if (TARGET_OFFER && oid2 === TARGET_OFFER) break;
                      }
                    }
                  }
                  if (!picked) {
                    S({ ev: "no_trial", m: "Tài khoản không có offer 0đ cho " + TARGET_SKU + " (offer hiện có: " + (seenOffers.join(", ") || "trống") + ")" });
                    return;
                  }
                  cachedPD = pd2;
                  cachedOffer = picked;
                  S({ ev: "chosen", sku: TARGET_SKU, offerId: String(picked.getOfferId() || "") });

                  if (MODE === "hook") {
                    installLaunchHook();
                    return;
                  }

                  var act = getActivity();
                  S({ ev: "activity", a: act ? String(act.getClass().getName()) : "null" });
                  if (!act) { S({ ev: "no_activity" }); return; }
                  var params = makeFlowParams(pd2, picked, null, null, OLD_TOKEN, null);
                  var Handler = Java.use("android.os.Handler");
                  var Looper = Java.use("android.os.Looper");
                  var R = Java.registerClass({
                    name: "mt2.R" + Date.now(),
                    implements: [Java.use("java.lang.Runnable")],
                    methods: {
                      run: function () {
                        try {
                          var Activity = Java.use("android.app.Activity");
                          var r2 = client.launchBillingFlow(Java.cast(act, Activity), params);
                          S({ ev: "launched", code: r2.getResponseCode(), msg: String(r2.getDebugMessage() || ""), hooked: false });
                        } catch (e) { S({ ev: "launch_err", m: String(e).slice(0, 200) }); }
                      }
                    }
                  });
                  Handler.$new(Looper.getMainLooper()).post(R.$new());
                  return;
                }
              }
            } catch (e) {
              S({ ev: "query_err", m: String(e).slice(0, 200) });
            }
            pending--;
            if (MODE === "scan" && pending <= 0) {
              try { client.endConnection(); } catch (e) {}
              S({ ev: "scan_done", total: totalValid, items: foundFree });
            }
          }
        }
      });

      var arr = Java.use("java.util.ArrayList").$new();
      for (var k = 0; k < chunk.length; k++) {
        arr.add(Prod.newBuilder().setProductId(chunk[k]).setProductType("subs").build());
      }
      client.queryProductDetailsAsync(Params.newBuilder().setProductList(arr).build(), PL.$new());
    });
  } catch (e) {
    S({ ev: "query_err", m: String(e).slice(0, 200) });
  }
}

startWork();
'''


def resource_path(rel_path: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base / rel_path


def cache_dir() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")) / "MeituTool"
    base.mkdir(parents=True, exist_ok=True)
    return base


CONFIG_FILE = "meitu_v3_config.json"


def load_config() -> dict:
    """Đọc cấu hình và cache kết quả quét từ thư mục AppData."""
    p = cache_dir() / CONFIG_FILE
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(cfg: dict):
    """Lưu cấu hình và cache kết quả quét ra file JSON."""
    p = cache_dir() / CONFIG_FILE
    try:
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def format_expiry(ms: int) -> str:
    """Định dạng timestamp mili-giây sang ngày giờ Việt Nam dễ đọc."""
    if not ms or ms <= 0:
        return "Không rõ"
    try:
        dt = datetime.datetime.fromtimestamp(ms / 1000.0)
        return dt.strftime("%d/%m/%Y %H:%M")
    except Exception:
        return "Không rõ"


def no_win() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def period_days(per: str) -> int:
    m = re.match(r"P(\d+)([YMWD])", str(per or "").upper())
    if not m:
        return 0
    val, unit = int(m.group(1)), m.group(2)
    return val * {"Y": 365, "M": 30, "W": 7, "D": 1}[unit]


def period_vn(per: str) -> str:
    m = re.match(r"P(\d+)([YMWD])", str(per or "").upper())
    if not m:
        return per
    val, unit = m.group(1), m.group(2)
    return f"{val} " + {"Y": "năm", "M": "tháng", "W": "tuần", "D": "ngày"}[unit]


def rank_offer(it: dict) -> tuple:
    """Xếp hạng gói Meitu từ xịn nhất đến thấp hơn (ưu tiên VIP+/SVIP & thời gian miễn phí dài)."""
    title = (it.get("title", "") or "").upper()
    sku = it.get("sku", "")
    days = period_days(it.get("per", ""))
    is_plus = ("VIP+" in title) or ("SVIP" in title) or ("svip" in sku.lower()) or ("vipplus" in sku.lower())
    # Ưu tiên đặc biệt: vip114 (VIP+ 1 tháng), vip23 (VIP 2 tháng), svip2/4 (SVIP/VIP+ 7 ngày)
    score = (1 if (is_plus and days >= 28) else 0, days + (20 if is_plus else 0), 1 if is_plus else 0)
    return (-score[0], -score[1], -score[2], sku)


def format_offer_label(it: dict) -> str:
    short = it["sku"].replace("com.meitu.mtxx.subscription.", "")
    title = (it.get("title", "") or "").upper()
    is_plus = ("VIP+" in title) or ("SVIP" in title) or ("svip" in short.lower()) or ("vipplus" in short.lower())
    tier = "VIP+/SVIP" if is_plus else "VIP"
    days = period_days(it.get("per", ""))
    if is_plus and days >= 28:
        badge = f"⭐ [XỊN NHẤT · {tier}]"
    elif days >= 55:
        badge = f"🔥 [LÂU NHẤT · {tier}]"
    elif is_plus:
        badge = f"✨ [{tier} · {period_vn(it['per'])}]"
    else:
        badge = f"📌 [{tier} · {period_vn(it['per'])}]"
    next_info = f" · sau đó {it.get('nextFmt','')}/{it.get('nextPer','')}" if it.get("nextFmt") else ""
    return f"{badge} {period_vn(it['per'])} miễn phí ({short}, {it['offerId']}{next_info})"


class MeituWorker:
    """Quản lý ADB đa thiết bị, chuyển tài khoản Google, Frida Hook và mở thanh toán Meitu."""

    def __init__(self, logger):
        self.log = logger
        self.adb_path = self.resolve_adb()
        self.serial = None
        self.preferred_serial = None
        self._synced_account = ""

    def resolve_adb(self) -> str:
        candidates = [os.environ.get("ADB_PATH", ""), shutil.which("adb") or ""]
        for drv in ("C", "D", "E", "F"):
            candidates.extend([
                f"{drv}:\\LDPlayer\\LDPlayer9\\adb.exe",
                f"{drv}:\\LDPlayer\\LDPlayer5\\adb.exe",
                f"{drv}:\\Program Files\\Netease\\MuMuPlayer-12.0\\shell\\adb.exe",
                f"{drv}:\\Program Files\\Netease\\MuMuPlayerGlobal-12.0\\shell\\adb.exe",
                f"{drv}:\\Program Files\\Netease\\MuMu\\nx_main\\adb.exe",
                f"{drv}:\\Program Files\\Netease\\MuMu\\nx_device\\12.0\\shell\\adb.exe",
            ])
        candidates.extend([
            os.path.expandvars(r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe"),
            str(resource_path("app_bundle/adb/adb.exe")),
        ])
        for p in candidates:
            if p and Path(p).exists():
                try:
                    r = subprocess.run([p, "version"], capture_output=True, timeout=5, creationflags=no_win())
                    if r.returncode == 0:
                        return p
                except Exception:
                    continue
        raise RuntimeError("Không tìm thấy adb.exe.")

    def adb(self, *args, timeout=60) -> str:
        cmd = [self.adb_path] + (["-s", self.serial] if self.serial else []) + list(args)
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=no_win())
        return p.stdout.decode("utf-8", "ignore").strip()

    def adb_global(self, *args, timeout=30) -> str:
        """Chạy lệnh ADB không gắn -s serial (dùng cho devices, connect, kill-server...)."""
        cmd = [self.adb_path] + list(args)
        p = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=no_win())
        return p.stdout.decode("utf-8", "ignore").strip()

    def list_devices(self) -> list[dict]:
        """Quét tất cả thiết bị/giả lập ADB đang kết nối kèm tên model."""
        out = self.adb_global("devices", "-l")
        lines = [l.strip() for l in out.splitlines()[1:] if "\tdevice" in l or " device " in l]
        if not lines:
            for port in ("5555", "16384", "7555", "16416", "62001", "21503"):
                try:
                    self.adb_global("connect", f"127.0.0.1:{port}", timeout=4)
                except Exception:
                    pass
            out = self.adb_global("devices", "-l")
            lines = [l.strip() for l in out.splitlines()[1:] if "\tdevice" in l or " device " in l]

        devices = []
        seen = set()
        for l in lines:
            parts = l.split()
            if len(parts) < 2 or parts[1] != "device":
                continue
            ser = parts[0]
            if ser in seen:
                continue
            seen.add(ser)
            m_mod = re.search(r"model:(\S+)", l)
            model = m_mod.group(1).replace("_", " ") if m_mod else "Android"
            devices.append({"serial": ser, "model": model, "label": f"{ser} ({model})"})
        return devices

    def connect_device(self, preferred_serial: str | None = None) -> str:
        if preferred_serial:
            self.preferred_serial = preferred_serial
        devices = self.list_devices()
        if not devices:
            self.serial = None
            raise RuntimeError("Không thấy LDPlayer / MuMu / thiết bị ADB. Hãy mở giả lập và bật gỡ lỗi ADB.")
        serials = [d["serial"] for d in devices]
        if self.preferred_serial and self.preferred_serial in serials:
            self.serial = self.preferred_serial
        else:
            self.serial = serials[0]
        return self.serial

    def restart_adb_server(self):
        """Khởi động lại ADB server khi giả lập bị treo kết nối."""
        self.log("🔄 Đang khởi động lại ADB server...")
        self.adb_global("kill-server", timeout=15)
        time.sleep(1)
        self.adb_global("start-server", timeout=20)
        self.log("✅ Đã khởi động lại ADB server.")

    def restart_meitu_app(self):
        """Khởi động lại ứng dụng Meitu trên thiết bị đang chọn."""
        self.connect_device()
        self.log("🔄 Đang khởi động lại Meitu...")
        self.adb("shell", f"am force-stop {PKG}")
        time.sleep(1)
        self.adb("shell", f"monkey -p {PKG} -c android.intent.category.LAUNCHER 1", timeout=20)
        time.sleep(4)
        self.log("✅ Đã mở lại Meitu.")

    def is_root_shell(self) -> bool:
        return "uid=0" in self.adb("shell", "id", timeout=10)

    def ensure_root(self):
        if self.is_root_shell():
            return
        try:
            self.adb("root", timeout=15)
            time.sleep(1.5)
        except Exception:
            pass
        if self.is_root_shell():
            return
        if "uid=0" not in self.adb("shell", "su -c id", timeout=15):
            raise RuntimeError("Thiết bị chưa bật quyền Root.")

    def run_root_shell(self, cmd: str, timeout=20) -> str:
        if self.is_root_shell():
            return self.adb("shell", cmd, timeout=timeout)
        safe = cmd.replace("'", "'\"'\"'")
        return self.adb("shell", f"su -c '{safe}'", timeout=timeout)

    def ensure_frida_server(self):
        if "frida-server" in self.adb("shell", "ps -A | grep frida-server || true"):
            ver = self.adb("shell", f"{FRIDA_REMOTE} --version 2>/dev/null || true")
            if FRIDA_VERSION in ver:
                return
            old_pid = self.adb("shell", "pidof frida-server || true")
            if old_pid:
                self.run_root_shell(f"kill -9 {old_pid}")
                time.sleep(1)

        abi = self.adb("shell", "getprop ro.product.cpu.abi").strip() or "x86_64"
        arch = {"arm64-v8a": "arm64", "armeabi-v7a": "arm", "armeabi": "arm",
                "x86_64": "x86_64", "x86": "x86"}.get(abi, "x86_64")
        local_bin = cache_dir() / f"frida-server-{FRIDA_VERSION}-{arch}"

        if not local_bin.exists():
            bundled = resource_path(f"app_bundle/frida-server-{FRIDA_VERSION}-android-{arch}.xz")
            if bundled.exists():
                self.log(f"⏳ Đang giải nén frida-server {FRIDA_VERSION} ({arch})...")
                with lzma.open(bundled, "rb") as src:
                    local_bin.write_bytes(src.read())
            else:
                url = (
                    f"https://github.com/frida/frida/releases/download/{FRIDA_VERSION}/"
                    f"frida-server-{FRIDA_VERSION}-android-{arch}.xz"
                )
                self.log(f"⏳ Đang tải frida-server {FRIDA_VERSION} ({arch})...")
                tmp_xz = cache_dir() / f"frida-server-{FRIDA_VERSION}-{arch}.xz"
                urllib.request.urlretrieve(url, str(tmp_xz))
                with lzma.open(tmp_xz, "rb") as src:
                    local_bin.write_bytes(src.read())

        need_push = True
        remote_size = self.adb("shell", f"wc -c < {FRIDA_REMOTE} 2>/dev/null || echo 0").strip()
        if remote_size.isdigit() and int(remote_size) == local_bin.stat().st_size:
            if FRIDA_VERSION in self.adb("shell", f"{FRIDA_REMOTE} --version 2>/dev/null || true"):
                need_push = False

        if need_push:
            self.log("⏳ Đang đẩy frida-server lên thiết bị (lần đầu)...")
            self.adb("push", str(local_bin), FRIDA_REMOTE, timeout=180)

        self.run_root_shell(f"chmod 755 {FRIDA_REMOTE}")
        self.run_root_shell(f"{FRIDA_REMOTE} -D </dev/null >/dev/null 2>&1 &", timeout=8)
        for _ in range(15):
            time.sleep(0.5)
            if "frida-server" in self.adb("shell", "ps -A | grep frida-server || true"):
                self.log(f"✅ Đã khởi động frida-server {FRIDA_VERSION}")
                return
        raise RuntimeError("Không khởi động được frida-server trên thiết bị.")

    def ensure_vending(self):
        if not self.adb("shell", f"pidof {VENDING}"):
            self.adb("shell", f"monkey -p {VENDING} -c android.intent.category.LAUNCHER 1", timeout=20)
            time.sleep(3)

    def list_accounts(self) -> list[str]:
        raw = self.adb("shell", "dumpsys account | grep 'Account {' | grep com.google || true")
        out = []
        for line in raw.splitlines():
            m = re.search(r"name=([^,]+)", line)
            if m:
                out.append(m.group(1).strip())
        return out

    def active_play_account(self) -> str:
        """Đọc tài khoản CH Play đang active dựa theo dấu thời gian mới nhất trong finsky.xml và tài khoản còn trên máy."""
        accs = {a.lower() for a in self.list_accounts()}
        xml = self.run_root_shell(
            f"grep 'last-session-activity-time:' /data/data/{VENDING}/shared_prefs/finsky.xml 2>/dev/null || true"
        )
        best_email, best_ts = "", -1
        for m in re.finditer(r'last-session-activity-time:([^"]+)"\s+value="(\d+)"', xml):
            em = m.group(1).strip().lower()
            ts = int(m.group(2))
            if (not accs or em in accs) and ts > best_ts:
                best_ts = ts
                best_email = em
        if best_email:
            return best_email
        inst = self.run_root_shell(
            f"cat /data/data/{VENDING}/shared_prefs/com.google.android.instantapps.installer.prefs.xml 2>/dev/null || true"
        )
        m2 = re.search(r'CURRENT_ACTIVE_PHONESKY_ACCOUNT">([^<]+)</string>', inst)
        em2 = m2.group(1).strip().lower() if m2 else ""
        return em2 if (not accs or em2 in accs) else ""

    def get_meitu_app_info(self) -> dict:
        """Đọc phiên bản (versionName, versionCode) của app Meitu đang cài trên thiết bị."""
        raw = self.adb("shell", f"dumpsys package {PKG} | grep -E 'versionName=|versionCode=' || true", timeout=15)
        v_name = ""
        v_code = ""
        m1 = re.search(r"versionName=([^\s]+)", raw)
        if m1:
            v_name = m1.group(1).strip()
        m2 = re.search(r"versionCode=(\d+)", raw)
        if m2:
            v_code = m2.group(1).strip()
        return {"version_name": v_name, "version_code": v_code}

    def discover_app_skus(self) -> list[str]:
        """Quét các SKU thuê bao thực tế đang được app Meitu lưu trong dữ liệu cục bộ để cập nhật theo app."""
        raw = self.run_root_shell(
            f"grep -rhoE 'com\\.meitu\\.mtxx\\.subscription\\.[A-Za-z0-9_]+' "
            f"/data/data/{PKG}/shared_prefs /data/data/{PKG}/files 2>/dev/null | sort -u || true",
            timeout=20,
        )
        found = []
        for line in raw.splitlines():
            s = line.strip()
            if s.startswith("com.meitu.mtxx.subscription.") and s not in found:
                found.append(s)
        return found

    def active_meitu_user(self) -> str:
        """Đọc UID, email & chi tiết VIP/SVIP hiện đang đăng nhập trong app Meitu."""
        xml = self.run_root_shell(
            f"cat /data/data/{PKG}/shared_prefs/ACCOUNT_TABLE.xml 2>/dev/null || true"
        )
        m = re.search(r'name="PREFERENCES_KEY_USER">([^<]+)</string>', xml)
        if not m:
            return ""
        raw = m.group(1).replace("&quot;", '"')
        try:
            j = json.loads(raw)
            uid = j.get("id") or j.get("old_account_uid")
            mail = j.get("email") or ""
            vip = j.get("vip") or {}
            if vip and isinstance(vip, dict):
                vtype = str(vip.get("vip_type") or vip.get("type") or vip.get("level") or "").upper()
                end_ms = vip.get("end_time") or vip.get("expire_time") or vip.get("invalid_time") or 0
                try:
                    end_num = int(end_ms)
                    if 0 < end_num < 10_000_000_000:
                        end_num *= 1000
                except Exception:
                    end_num = 0
                exp_txt = f" (hạn {format_expiry(end_num)})" if end_num else ""
                vip_txt = f"ĐANG CÓ {vtype or 'VIP'}{exp_txt}"
            elif vip:
                vip_txt = "ĐANG CÓ VIP"
            else:
                vip_txt = "Chưa có VIP"
            return f"UID {uid} ({mail}) · {vip_txt}"
        except Exception:
            return ""

    def ui_nodes(self):
        self.adb("shell", "uiautomator dump /sdcard/ui_mt2.xml")
        xml = self.adb("shell", "cat /sdcard/ui_mt2.xml")
        res = []
        for m in re.finditer(r"<node[^>]*>", xml):
            s = m.group(0)
            t = re.search(r'text="([^"]*)"', s)
            d = re.search(r'content-desc="([^"]*)"', s)
            b = re.search(r'bounds="\[(\d+),(\d+)\]\[(\d+),(\d+)\]"', s)
            if not b:
                continue
            res.append({
                "text": (t.group(1) if t else "") or "",
                "desc": (d.group(1) if d else "") or "",
                "x": (int(b.group(1)) + int(b.group(3))) // 2,
                "y": (int(b.group(2)) + int(b.group(4))) // 2,
            })
        return res

    def _sync_play_app_account(self, want_email: str, force_stop_if_changed: bool = True) -> bool:
        """Đồng bộ chủ sở hữu app Meitu trong localappstate.db của CH Play và dọn cache Billing nếu cần."""
        want = want_email.strip()
        remote_db = f"/data/data/{VENDING}/databases/localappstate.db"
        tmp_remote = "/data/local/tmp/mt_las.db"
        tmp_local = cache_dir() / "mt_las.db"
        db_changed = False

        owner = self.run_root_shell(f"stat -c '%u:%g' /data/data/{VENDING} 2>/dev/null || true").strip()
        exists = self.run_root_shell(f"[ -f {remote_db} ] && echo 1 || echo 0").strip()
        if exists == "1":
            try:
                self.run_root_shell(f"cp {remote_db} {tmp_remote} && chmod 666 {tmp_remote}", timeout=20)
                if tmp_local.exists():
                    tmp_local.unlink()
                self.adb("pull", tmp_remote, str(tmp_local), timeout=30)
                if tmp_local.exists():
                    con = sqlite3.connect(str(tmp_local))
                    cur = con.cursor()
                    cols = [r[1] for r in cur.execute("PRAGMA table_info(appstate)").fetchall()]
                    if "package_name" in cols and "account" in cols:
                        row = cur.execute(
                            "SELECT account FROM appstate WHERE package_name = ?", (PKG,)
                        ).fetchone()
                        if row and (row[0] or "").lower() != want.lower():
                            if force_stop_if_changed:
                                self.adb("shell", f"am force-stop {VENDING}")
                                self.adb("shell", f"am force-stop {PKG}")
                            cur.execute(
                                "UPDATE appstate SET account = ? WHERE package_name = ?",
                                (want, PKG),
                            )
                            con.commit()
                            db_changed = True
                            self.log(f"🔧 Đã chuyển chủ sở hữu Meitu trong CH Play DB: {row[0]} → {want}")
                    con.close()
                    if db_changed:
                        self.adb("push", str(tmp_local), tmp_remote, timeout=30)
                        self.run_root_shell(
                            f"rm -f {remote_db}-wal {remote_db}-shm && "
                            f"cp {tmp_remote} {remote_db} && chmod 660 {remote_db}"
                            + (f" && chown {owner} {remote_db}" if ":" in owner else ""),
                            timeout=20,
                        )
            except Exception as e:
                self.log(f"⚠️ Không đồng bộ được localappstate.db: {e}")
            finally:
                try:
                    if tmp_local.exists():
                        tmp_local.unlink()
                except Exception:
                    pass

        if db_changed or not force_stop_if_changed:
            inst_xml = f"/data/data/{VENDING}/shared_prefs/com.google.android.instantapps.installer.prefs.xml"
            self.run_root_shell(
                f"if [ -f {inst_xml} ]; then "
                f"sed -i 's|<string name=\"CURRENT_ACTIVE_PHONESKY_ACCOUNT\">[^<]*</string>|<string name=\"CURRENT_ACTIVE_PHONESKY_ACCOUNT\">{want}</string>|g' {inst_xml}; "
                f"fi",
                timeout=15,
            )
            self.run_root_shell(
                f"rm -rf /data/data/{VENDING}/cache/* /data/data/{VENDING}/code_cache/* 2>/dev/null || true",
                timeout=20,
            )
        return db_changed

    def switch_play_account(self, target_email: str) -> bool:
        """Chuyển tài khoản CH Play sang email mong muốn; chỉ khởi động lại Meitu khi thực sự đổi nick để tránh văng app."""
        want = target_email.strip().lower()
        self.connect_device()
        self.ensure_root()

        cur = self.active_play_account()
        if cur == want:
            if self._synced_account == want:
                self.log(f"✅ CH Play đang ở đúng tài khoản: {want} (giữ nguyên App Meitu không bị tắt).")
                return True
            db_changed = self._sync_play_app_account(target_email.strip(), force_stop_if_changed=True)
            self._synced_account = want
            if db_changed:
                self.log("▶ Đang mở lại Meitu sau khi đồng bộ DB CH Play...")
                self.adb("shell", f"monkey -p {PKG} -c android.intent.category.LAUNCHER 1", timeout=20)
                time.sleep(4)
            else:
                self.log(f"✅ CH Play & DB đã đồng bộ đúng tài khoản: {want} (không tắt Meitu).")
            return True

        self.log(f"▶ Đang chuyển CH Play sang tài khoản: {want} (trước đó: {cur or 'không rõ'})...")
        self.adb("shell", f"am force-stop {VENDING}")
        self.adb("shell", f"am force-stop {PKG}")
        self._sync_play_app_account(target_email.strip(), force_stop_if_changed=False)
        self.adb("shell", f"am start -n {VENDING}/com.google.android.finsky.activities.MainActivity --es authAccount {want}")
        time.sleep(7)

        if self.active_play_account() != want:
            # Fallback click UI trong CH Play
            for n in self.ui_nodes():
                if any(k in n["desc"] for k in ("Tài khoản và chế độ cài đặt", "Account and settings", "账号和设置")):
                    self.adb("shell", f"input tap {n['x']} {n['y']}")
                    time.sleep(2.5)
                    break
            for n in self.ui_nodes():
                if any(k in n["desc"] for k in ("Mở rộng danh sách tài khoản", "Expand account list", "展开账号列表")):
                    self.adb("shell", f"input tap {n['x']} {n['y']}")
                    time.sleep(2.5)
                    break
            for n in self.ui_nodes():
                if want in (n["text"] + " " + n["desc"]).lower():
                    self.adb("shell", f"input tap {n['x']} {n['y']}")
                    time.sleep(5)
                    break
            self.adb("shell", "input keyevent 4")
            time.sleep(1)

        got = self.active_play_account()
        if got == want:
            self._synced_account = want
            self.log(f"✅ Đã chuyển CH Play sang: {want}")
            self.log("▶ Đang mở lại Meitu để đồng bộ tài khoản CH Play mới...")
            self.adb("shell", f"monkey -p {PKG} -c android.intent.category.LAUNCHER 1", timeout=20)
            time.sleep(5)
            return True

        self.log(f"⚠️ CH Play hiện đang báo tài khoản là [{got or 'không rõ'}]. Hãy tự bấm đổi trong CH Play nếu cần.")
        return False

    def read_meitu_purchases(self, filter_email: str = "") -> list[dict]:
        remote = "/data/local/tmp/mt2_lib.db"
        self.run_root_shell(f"cp /data/data/{VENDING}/databases/library.db {remote} 2>/dev/null; chmod 666 {remote}", timeout=20)
        tmp = cache_dir() / "mt2_lib.db"
        try:
            if tmp.exists():
                tmp.unlink()
            self.adb("pull", remote, str(tmp), timeout=40)
        except Exception:
            return []
        if not tmp.exists():
            return []
        items = []
        try:
            con = sqlite3.connect(str(tmp))
            rows = con.cursor().execute(
                "select account, doc_id, subs_valid_until_time, inapp_purchase_data "
                "from ownership where doc_id like '%mtxx%' or doc_id like '%meitu%'"
            ).fetchall()
            now_ms = int(time.time() * 1000)
            for account, doc_id, valid, data in rows:
                if filter_email and account.lower() != filter_email.lower():
                    continue
                if not data:
                    continue
                try:
                    j = json.loads(data)
                except Exception:
                    continue
                tk = j.get("purchaseToken")
                if not tk:
                    continue
                items.append({
                    "account": account,
                    "productId": j.get("productId", doc_id),
                    "orderId": j.get("orderId", ""),
                    "token": tk,
                    "alive": int(valid or 0) > now_ms,
                    "renewing": bool(j.get("autoRenewing", True)),
                    "valid": int(valid or 0),
                })
            con.close()
        except Exception:
            pass
        finally:
            try:
                tmp.unlink()
            except Exception:
                pass
        items.sort(key=lambda x: (x["alive"] and x["renewing"], x["alive"], x["valid"]), reverse=True)
        return items

    def refresh_overview(self, preferred_serial: str | None = None) -> dict:
        devices = self.list_devices()
        self.connect_device(preferred_serial=preferred_serial)
        self.ensure_root()
        self.ensure_frida_server()
        self.ensure_vending()

        accs = self.list_accounts()
        active_play = self.active_play_account()
        meitu_user = self.active_meitu_user()
        app_info = self.get_meitu_app_info()
        has_mt = PKG in self.adb("shell", f"pm list packages {PKG}")
        purchases = self.read_meitu_purchases()

        ver_str = f"v{app_info['version_name']}" if app_info.get("version_name") else "không rõ"
        self.log(f"✅ Thiết bị ({len(devices)}): {self.serial} | Meitu App: {ver_str} | ADB: {self.adb_path}")
        self.log(f"✅ Tài khoản Google trên máy ({len(accs)}): {', '.join(accs) if accs else 'Chưa có'}")
        self.log(f"ℹ️ Tài khoản CH Play đang chọn: {active_play or 'Không rõ'}")
        self.log(f"ℹ️ Tài khoản Meitu đang đăng nhập: {meitu_user or 'Chưa đăng nhập / Khách'}")
        if purchases:
            for p in purchases:
                st = "đang gia hạn" if p["renewing"] else "đã hủy"
                vl = "còn hạn" if p["alive"] else "hết hạn"
                exp = format_expiry(p["valid"])
                self.log(f"   • Lịch sử gói Meitu ({p['account']}): {p['productId']} ({vl}, {st}, hạn: {exp})")
        else:
            self.log("ℹ️ Chưa có lịch sử mua gói Meitu nào trên máy.")
        return {
            "serial": self.serial,
            "devices": devices,
            "accounts": accs,
            "active_play": active_play,
            "meitu_user": meitu_user,
            "app_info": app_info,
            "has_meitu": has_mt,
            "purchases": purchases,
        }

    def get_frida_device(self):
        import frida
        if self.serial:
            try:
                return frida.get_device(self.serial, timeout=4)
            except Exception:
                pass
        try:
            return frida.get_usb_device(timeout=5)
        except Exception:
            self.adb("forward", "tcp:27042", "tcp:27042", timeout=10)
            return frida.get_device_manager().add_remote_device("127.0.0.1:27042")

    def ensure_meitu_pid(self) -> int:
        pid = self.adb("shell", f"pidof {PKG} || true").strip()
        if not pid.isdigit():
            self.log("▶ Đang mở ứng dụng Meitu...")
            self.adb("shell", f"monkey -p {PKG} -c android.intent.category.LAUNCHER 1", timeout=20)
            time.sleep(6)
            pid = self.adb("shell", f"pidof {PKG} || true").strip()
        if not pid.isdigit():
            raise RuntimeError("Không mở được app Meitu.")
        return int(pid)

    def scan_free_offers(self, target_email: str = "", extra_skus: list[str] | None = None) -> list[tuple[str, str, str, str]]:
        if target_email:
            self.switch_play_account(target_email)
        else:
            self.connect_device()
            self.ensure_root()
            self.ensure_frida_server()
            self.ensure_vending()

        pid = self.ensure_meitu_pid()
        self.log(f"▶ Đang quét gói miễn phí từ Google Play cho tài khoản [{self.active_play_account() or target_email}]...")

        app_skus = self.discover_app_skus()
        if app_skus:
            self.log(f"🔎 Trích xuất được {len(app_skus)} SKU trực tiếp từ app Meitu đang cài trên máy.")

        skus = [
            "com.meitu.mtxx.subscription.vip",
            "com.meitu.mtxx.subscription.svip",
            "com.meitu.mtxx.subscription.svip_month",
            "com.meitu.mtxx.subscription.svip_year",
            "com.meitu.mtxx.subscription.svip_week",
            "com.meitu.mtxx.subscription.svip_1m",
            "com.meitu.mtxx.subscription.svip_1y",
            "com.meitu.mtxx.subscription.svip_1w",
            "com.meitu.mtxx.subscription.svip_trial",
            "com.meitu.mtxx.subscription.vip_plus",
            "com.meitu.mtxx.subscription.vipplus",
        ]
        for s in app_skus:
            if s not in skus:
                skus.append(s)
        for i in range(1, 301):
            s = f"com.meitu.mtxx.subscription.vip{i}"
            if s not in skus:
                skus.append(s)
        for i in range(1, 121):
            s = f"com.meitu.mtxx.subscription.svip{i}"
            if s not in skus:
                skus.append(s)
        for i in range(1, 51):
            s = f"com.meitu.mtxx.subscription.vipplus{i}"
            if s not in skus:
                skus.append(s)
        if extra_skus:
            for raw in extra_skus:
                s = raw.strip()
                if not s:
                    continue
                if not s.startswith("com."):
                    s = f"com.meitu.mtxx.subscription.{s}"
                if s not in skus:
                    skus.append(s)

        js = MEITU_FRIDA_JS.replace('var SKUS = [];', f'var SKUS = {json.dumps(skus)};', 1)
        dev = self.get_frida_device()
        sess = dev.attach(pid)
        done = threading.Event()
        found = []

        def on_msg(m, _):
            if m.get("type") == "error":
                self.log(f"❌ Lỗi Frida JS: {m.get('description') or m}")
                done.set()
                return
            p = m.get("payload") or {}
            if not isinstance(p, dict):
                return
            ev = p.get("ev")
            if ev == "setup" and p.get("code") != 0:
                self.log(f"❌ Billing setup lỗi code={p.get('code')}: {p.get('msg', '')}")
                done.set()
            elif ev == "scan_done":
                items = p.get("items") or []
                items.sort(key=rank_offer)
                self.log(f"✅ Đã quét {p.get('total', 0)} gói, tìm thấy {len(items)} offer MIỄN PHÍ (đã xếp từ XỊN NHẤT lên đầu):")
                for idx, it in enumerate(items[:15], 1):
                    lbl = format_offer_label(it)
                    self.log(f"   {idx:2d}. {lbl}")
                if len(items) > 15:
                    self.log(f"   ... và {len(items) - 15} gói khác (xem đủ trong ô danh sách chọn)")
                for it in items:
                    found.append((it["sku"], it["offerId"], it["per"], format_offer_label(it)))
                done.set()
            elif ev in ("boot_err", "query_err"):
                self.log(f"❌ Lỗi ({ev}): {p.get('m', '')}")
                done.set()

        sc = sess.create_script(js)
        sc.on("message", on_msg)
        sc.load()
        done.wait(timeout=25)
        try:
            sess.detach()
        except Exception:
            pass
        return found

    def prepare_session(self, mode: str, sku: str, offer_id: str, target_email: str, try_stack: bool, on_detached=None):
        """Chạy MODE 'hook' (giữ session chờ bấm trong Meitu) hoặc 'launch' (mở thẳng)."""
        if target_email:
            self.switch_play_account(target_email)
        else:
            self.connect_device()
            self.ensure_root()
            self.ensure_frida_server()
            self.ensure_vending()

        pid = self.ensure_meitu_pid()
        old_tok = ""
        if try_stack:
            purchases = self.read_meitu_purchases(filter_email=target_email)
            alive_list = [p for p in purchases if p.get("alive")]
            if alive_list:
                old_tok = alive_list[0]["token"]
                self.log(f"ℹ️ Đã nạp token gói Meitu còn hạn của {alive_list[0]['account']} ({old_tok[:14]}…) để chuyển/nâng cấp.")
            elif purchases:
                self.log("ℹ️ Gói Meitu cũ của nick này đã hết hạn — tự động bỏ qua --stack để mở gói mới bình thường.")
            else:
                self.log("ℹ️ Chưa có gói Meitu cũ trên tài khoản này — sẽ mở gói mới bình thường.")

        js = MEITU_FRIDA_JS
        js = js.replace('var MODE = "scan";', f'var MODE = {json.dumps(mode)};', 1)
        js = js.replace('var TARGET_SKU = "";', f'var TARGET_SKU = {json.dumps(sku)};', 1)
        js = js.replace('var TARGET_OFFER = "";', f'var TARGET_OFFER = {json.dumps(offer_id)};', 1)
        if old_tok:
            js = js.replace('var OLD_TOKEN = "";', f'var OLD_TOKEN = {json.dumps(old_tok)};', 1)

        dev = self.get_frida_device()
        sess = dev.attach(pid)
        if on_detached:
            sess.on("detached", on_detached)
        ready = threading.Event()
        result_box = {"ok": False}

        def on_msg(m, _):
            if m.get("type") == "error":
                self.log(f"❌ Lỗi Frida JS: {m.get('description') or m}")
                ready.set()
                return
            p = m.get("payload") or {}
            if not isinstance(p, dict):
                return
            ev = p.get("ev")
            if ev == "setup" and p.get("code") != 0:
                self.log(f"❌ Billing setup lỗi code={p.get('code')}: {p.get('msg', '')}")
                ready.set()
            elif ev == "chosen":
                self.log(f"🎯 Đã nạp sẵn gói: {p.get('sku')} ({p.get('offerId')})")
            elif ev == "hook_ready":
                result_box["ok"] = True
                self.log(
                    "🟢 ĐÃ BẬT HOOK CHỜ TRONG MEITU!\n"
                    "👉 Bây giờ hãy mở trang VIP ngay bên trong app Meitu trên giả lập và BẤM NÚT MUA / DÙNG THỬ bất kỳ!\n"
                    "   • Tool sẽ tự giữ nguyên tài khoản Meitu (obfuscatedAccountId) và tráo sang gói bạn đã chọn.\n"
                    "   • Luôn kiểm tra chữ «Miễn phí / 0 ₫» và đúng email Google ở góc trên bảng thanh toán trước khi bấm Đăng ký!"
                )
                ready.set()
            elif ev == "hook_intercepted":
                self.log(
                    f"⚡ ĐÃ BẮT ĐƯỢC NÚT MUA MEITU! Đang tráo sang {p.get('sku')} ({p.get('offerId')})\n"
                    f"   • Giữ nguyên tài khoản Meitu ID: {p.get('accId') or '(trống)'} | Profile: {p.get('profId') or '(trống)'}"
                )
            elif ev == "stack_applied":
                self.log(f"ℹ️ Đã áp dụng SubscriptionUpdateParams (mode={p.get('mode')}, ok={p.get('ok')})")
            elif ev == "launched":
                result_box["ok"] = True
                self.log(f"✅ Đã mở bảng thanh toán CH Play (code={p.get('code')} {p.get('msg', '')})")
                if not p.get("hooked"):
                    ready.set()
            elif ev == "purchase_cb":
                code = p.get("code")
                self.log(f"📣 Kết quả thanh toán từ Play: code={code} {p.get('msg', '')}")
                if code == 0:
                    def _verify_vip():
                        time.sleep(3)
                        try:
                            st_user = self.active_meitu_user()
                            self.log(f"🎉 THANH TOÁN THÀNH CÔNG! Trạng thái Meitu hiện tại: {st_user or 'Chưa đọc được'}")
                            self.log("👉 Nhớ bấm [4. Gói thuê bao (Hủy)] để hủy tự gia hạn trước khi hết hạn miễn phí.")
                        except Exception:
                            pass
                    threading.Thread(target=_verify_vip, daemon=True).start()
            elif ev in ("no_trial", "boot_err", "query_err", "launch_err", "no_activity", "hook_err", "stack_err"):
                self.log(f"❌ {ev}: {p.get('m', '')}")
                if ev not in ("hook_err", "stack_err"):
                    ready.set()

        sc = sess.create_script(js)
        sc.on("message", on_msg)
        sc.load()
        ready.wait(timeout=20)
        return sess, sc, result_box["ok"]

    def open_subscriptions(self):
        self.connect_device()
        self.log("▶ Đang mở trang Gói thuê bao trên CH Play...")
        self.adb("shell", "am start -a android.intent.action.VIEW -d 'https://play.google.com/store/account/subscriptions'")
        self.log("✅ Đã mở trang Gói thuê bao — nhớ kiểm tra và hủy tự gia hạn trước hạn.")

    def audit_play_purchases(self) -> list[dict]:
        """Truy vấn biên lai Google Play Billing đang gắn với Meitu và đối chiếu UID đang đăng nhập."""
        self.connect_device()
        self.ensure_root()
        self.ensure_frida_server()
        self.ensure_vending()
        pid = self.ensure_meitu_pid()

        js = MEITU_FRIDA_JS.replace('var MODE = "scan";', 'var MODE = "audit";', 1)
        dev = self.get_frida_device()
        sess = dev.attach(pid)
        done = threading.Event()
        items_box = []

        def on_msg(m, _):
            if m.get("type") == "error":
                self.log(f"❌ Lỗi Frida JS (audit): {m.get('description') or m}")
                done.set()
                return
            p = m.get("payload") or {}
            if not isinstance(p, dict):
                return
            ev = p.get("ev")
            if ev == "setup" and p.get("code") != 0:
                self.log(f"❌ Billing setup lỗi code={p.get('code')}: {p.get('msg', '')}")
                done.set()
            elif ev == "audit_done":
                items = p.get("items") or []
                items_box.extend(items)
                cur_play = self.active_play_account() or "không rõ"
                if not items:
                    self.log(f"ℹ️ Google Play ({cur_play}) hiện không có gói thuê bao Meitu nào đang active trên máy này.")
                else:
                    self.log(f"🧾 Tìm thấy {len(items)} biên lai trên Google Play ({cur_play}):")
                    for idx, it in enumerate(items, 1):
                        prods = ", ".join(it.get("products") or [])
                        ack_txt = "đã xác nhận" if it.get("ack") else "CHƯA XÁC NHẬN (Meitu chưa nhận!)"
                        ren_txt = "đang gia hạn" if it.get("renew") else "đã hủy gia hạn"
                        acc_id = it.get("accId") or "(trống)"
                        self.log(
                            f"   {idx}. {prods} | Order: {it.get('orderId')} | {ack_txt} | {ren_txt} | "
                            f"Meitu accId trong biên lai: {acc_id}"
                        )
                done.set()
            elif ev in ("boot_err", "audit_err"):
                self.log(f"❌ Lỗi ({ev}): {p.get('m', '')}")
                done.set()

        sc = sess.create_script(js)
        sc.on("message", on_msg)
        sc.load()
        done.wait(timeout=15)
        try:
            sess.detach()
        except Exception:
            pass
        return items_box


class MeituV4App(ctk.CTk):
    """Giao diện MeituTool v4: cập nhật SKU động theo app Meitu, quản lý nick & gói, đa thiết bị ADB, 1-Click Auto Hook."""

    def __init__(self):
        super().__init__()
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("MeituTool v4 · Bản Xịn · Cập Nhật Theo App Meitu")
        self.geometry("960x790")
        self.minsize(860, 690)
        self.configure(fg_color="#0b0d11")

        ico = resource_path("app_bundle/meitu_app.ico")
        if ico.exists():
            try:
                self.iconbitmap(str(ico))
            except Exception:
                pass

        self.cfg = load_config()
        self.worker = None
        self.busy = False
        self.devices = []
        self.last_overview = {}
        self.all_presets = list(DEFAULT_PRESETS)
        self.filtered_presets = list(DEFAULT_PRESETS)
        self.hook_sess = None
        self.hook_script = None
        self.buttons = []

        self._build_ui()
        self.after(200, self._init_worker)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        # Header & Device selector
        top = ctk.CTkFrame(self, fg_color="#13161d", corner_radius=12, border_width=1, border_color="#232936")
        top.pack(fill="x", padx=16, pady=(12, 8))

        r = ctk.CTkFrame(top, fg_color="transparent")
        r.pack(fill="x", padx=14, pady=(10, 6))
        ctk.CTkLabel(
            r,
            text="MeituTool v4 · Cập Nhật Theo App · Quản Lý Đa Thiết Bị",
            font=("Segoe UI", 16, "bold"),
            text_color="#f472b6",
        ).pack(side="left")

        ctk.CTkButton(
            r, text="? Hướng dẫn", width=95, height=28,
            fg_color="#20262f", hover_color="#2b3340", command=self._show_help
        ).pack(side="right")

        ctk.CTkButton(
            r, text="📊 Quản lý Nick", width=115, height=28,
            fg_color="#1e293b", hover_color="#334155", command=self._show_accounts_manager
        ).pack(side="right", padx=(0, 6))

        b_check_vip = ctk.CTkButton(
            r, text="Kiểm tra VIP", width=100, height=28,
            fg_color="#0f766e", hover_color="#0d9488", command=lambda: self._run("check_vip")
        )
        b_check_vip.pack(side="right", padx=(0, 6))
        self.buttons.append(b_check_vip)

        b_restart_mt = ctk.CTkButton(
            r, text="Mở lại Meitu", width=100, height=28,
            fg_color="#20262f", hover_color="#2b3340", command=lambda: self._run("restart_meitu")
        )
        b_restart_mt.pack(side="right", padx=(0, 6))
        self.buttons.append(b_restart_mt)

        b_restart_adb = ctk.CTkButton(
            r, text="Reset ADB", width=88, height=28,
            fg_color="#20262f", hover_color="#2b3340", command=lambda: self._run("restart_adb")
        )
        b_restart_adb.pack(side="right", padx=(0, 6))
        self.buttons.append(b_restart_adb)

        dev_row = ctk.CTkFrame(top, fg_color="transparent")
        dev_row.pack(fill="x", padx=14, pady=(0, 6))
        dev_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(dev_row, text="Thiết bị ADB:", font=("Segoe UI", 12, "bold"), text_color="#cbd5e1").grid(row=0, column=0, padx=(0, 8))
        self.combo_dev = ctk.CTkComboBox(
            dev_row, values=["(Đang quét thiết bị...)"], height=30, font=("Segoe UI", 12),
            state="readonly", command=self._on_device_changed
        )
        self.combo_dev.set("(Đang quét thiết bị...)")
        self.combo_dev.grid(row=0, column=1, sticky="ew", padx=(0, 8))

        self.lbl_info_pill = ctk.CTkLabel(
            dev_row, text="Meitu: chưa đọc", font=("Segoe UI", 11.5), text_color="#94a3b8"
        )
        self.lbl_info_pill.grid(row=0, column=2, sticky="e")

        status_row = ctk.CTkFrame(top, fg_color="transparent")
        status_row.pack(fill="x", padx=14, pady=(0, 8))
        self.lbl_status = ctk.CTkLabel(status_row, text="Trạng thái: Đang khởi tạo...", font=("Segoe UI", 12), text_color="#8c96ac")
        self.lbl_status.pack(side="left")
        self.progress = ctk.CTkProgressBar(status_row, width=180, height=8, mode="indeterminate")
        self.progress.pack(side="right")
        self.progress.set(0)

        # Step 1: Google Account selector
        acc_card = ctk.CTkFrame(self, fg_color="#13161d", corner_radius=12, border_width=1, border_color="#232936")
        acc_card.pack(fill="x", padx=16, pady=(0, 8))

        ctk.CTkLabel(
            acc_card,
            text="Bước 1 · Chọn tài khoản Google (tự nạp lại gói đã quét nếu có trong cache):",
            font=("Segoe UI", 12.5, "bold"),
            text_color="#e8eaf0",
        ).pack(anchor="w", padx=14, pady=(10, 6))

        acc_row = ctk.CTkFrame(acc_card, fg_color="transparent")
        acc_row.pack(fill="x", padx=14, pady=(0, 10))
        acc_row.grid_columnconfigure(0, weight=1)

        self.combo_acc = ctk.CTkComboBox(
            acc_row, values=["(Bấm 'Làm mới DS' để lấy danh sách tài khoản)"],
            height=34, font=("Segoe UI", 12.5), state="readonly", command=self._on_account_changed
        )
        self.combo_acc.set("(Bấm 'Làm mới DS' để lấy danh sách tài khoản)")
        self.combo_acc.grid(row=0, column=0, padx=(0, 8), sticky="ew")

        b_ref = ctk.CTkButton(acc_row, text="Làm mới DS", width=110, height=34, fg_color="#20262f", hover_color="#2b3340", command=lambda: self._run("refresh"))
        b_ref.grid(row=0, column=1, padx=(0, 6))
        self.buttons.append(b_ref)

        b_sw = ctk.CTkButton(acc_row, text="Chuyển CH Play sang nick này", width=200, height=34, fg_color="#2563eb", hover_color="#1d4ed8", command=lambda: self._run("switch"))
        b_sw.grid(row=0, column=2)
        self.buttons.append(b_sw)

        # Step 2: Offer ranking, filter & selector
        offer_card = ctk.CTkFrame(self, fg_color="#13161d", corner_radius=12, border_width=1, border_color="#232936")
        offer_card.pack(fill="x", padx=16, pady=(0, 8))

        head2 = ctk.CTkFrame(offer_card, fg_color="transparent")
        head2.pack(fill="x", padx=14, pady=(10, 6))
        ctk.CTkLabel(
            head2,
            text="Bước 2 · Chọn & lọc gói Meitu miễn phí:",
            font=("Segoe UI", 12.5, "bold"),
            text_color="#e8eaf0",
        ).pack(side="left")

        b_scan = ctk.CTkButton(head2, text="Quét gói miễn phí của nick này", width=215, height=30, fg_color="#059669", hover_color="#047857", font=("Segoe UI", 12, "bold"), command=lambda: self._run("scan"))
        b_scan.pack(side="right")
        self.buttons.append(b_scan)

        self.seg_filter = ctk.CTkSegmentedButton(
            head2, values=["Tất cả", "Chỉ VIP+", "≥ 1 tháng"],
            height=28, font=("Segoe UI", 11.5), command=lambda _: self._apply_offer_filter()
        )
        self.seg_filter.set("Tất cả")
        self.seg_filter.pack(side="right", padx=(0, 10))

        self.combo_offer = ctk.CTkComboBox(offer_card, values=[p[3] for p in self.filtered_presets], height=36, font=("Segoe UI", 12), state="readonly")
        self.combo_offer.set(self.filtered_presets[0][3])
        self.combo_offer.pack(fill="x", padx=14, pady=(0, 8))

        opt_row = ctk.CTkFrame(offer_card, fg_color="transparent")
        opt_row.pack(fill="x", padx=14, pady=(0, 10))
        opt_row.grid_columnconfigure(0, weight=1)

        self.var_stack = ctk.BooleanVar(value=bool(self.cfg.get("try_stack", False)))
        ctk.CTkSwitch(
            opt_row,
            text="Chế độ nâng cấp/chuyển gói (--stack: bật nếu nick Google đã có gói Meitu đang chạy)",
            variable=self.var_stack,
            font=("Segoe UI", 12),
            command=self._save_prefs,
        ).grid(row=0, column=0, sticky="w")

        self.entry_extra_sku = ctk.CTkEntry(
            opt_row, width=210, height=28, font=("Segoe UI", 11.5),
            placeholder_text="SKU thêm khi quét (vd: vip255, svip105)"
        )
        if self.cfg.get("extra_skus"):
            self.entry_extra_sku.insert(0, self.cfg["extra_skus"])
        self.entry_extra_sku.grid(row=0, column=1, sticky="e")

        # Step 3: Action buttons
        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.pack(fill="x", padx=16, pady=(0, 8))
        grid.grid_columnconfigure((0, 1, 2, 3), weight=1)

        b_auto = ctk.CTkButton(
            grid,
            text="⚡ 1-Click Auto Hook",
            height=42,
            font=("Segoe UI", 12.5, "bold"),
            fg_color="#7c3aed",
            hover_color="#6d28d9",
            command=lambda: self._run("auto_hook"),
        )
        b_auto.grid(row=0, column=0, padx=(0, 5), sticky="ew")
        self.buttons.append(b_auto)

        self.btn_hook = ctk.CTkButton(
            grid,
            text="3A. Bật HOOK (Mua trong Meitu)",
            height=42,
            font=("Segoe UI", 12.5, "bold"),
            fg_color="#db2777",
            hover_color="#be185d",
            command=self._toggle_hook,
        )
        self.btn_hook.grid(row=0, column=1, padx=4, sticky="ew")

        b_direct = ctk.CTkButton(
            grid,
            text="3B. Mở thẳng thanh toán",
            height=42,
            font=("Segoe UI", 12, "bold"),
            fg_color="#20262f",
            hover_color="#2b3340",
            border_width=1,
            border_color="#313a48",
            command=lambda: self._run("launch"),
        )
        b_direct.grid(row=0, column=2, padx=4, sticky="ew")
        self.buttons.append(b_direct)

        b_subs = ctk.CTkButton(
            grid,
            text="4. Gói thuê bao (Hủy)",
            height=42,
            font=("Segoe UI", 12, "bold"),
            fg_color="#20262f",
            hover_color="#2b3340",
            border_width=1,
            border_color="#313a48",
            command=lambda: self._run("subs"),
        )
        b_subs.grid(row=0, column=3, padx=(5, 0), sticky="ew")
        self.buttons.append(b_subs)

        # Log area
        log_frame = ctk.CTkFrame(self, fg_color="#13161d", corner_radius=12, border_width=1, border_color="#232936")
        log_frame.pack(fill="both", expand=True, padx=16, pady=(0, 14))

        log_head = ctk.CTkFrame(log_frame, fg_color="transparent")
        log_head.pack(fill="x", padx=14, pady=(8, 4))
        ctk.CTkLabel(log_head, text="Nhật ký thực thi", font=("Segoe UI", 12, "bold"), text_color="#98a1b3").pack(side="left")

        ctk.CTkButton(log_head, text="Mở Cache", width=80, height=24, font=("Segoe UI", 11), fg_color="#20262f", hover_color="#2b3340", command=self._open_cache_dir).pack(side="right")
        ctk.CTkButton(log_head, text="Lưu Log", width=74, height=24, font=("Segoe UI", 11), fg_color="#20262f", hover_color="#2b3340", command=self._export_log).pack(side="right", padx=(0, 6))
        ctk.CTkButton(log_head, text="Xóa Log", width=74, height=24, font=("Segoe UI", 11), fg_color="#20262f", hover_color="#2b3340", command=self._clear_log).pack(side="right", padx=(0, 6))

        self.txt_log = ctk.CTkTextbox(
            log_frame, fg_color="#0a0d12", text_color="#d7deed",
            font=("Consolas", 11.5), border_width=1, border_color="#1d2532", wrap="word"
        )
        self.txt_log.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        self.txt_log.configure(state="disabled")

    def log(self, text: str):
        ts = datetime.datetime.now().strftime("%H:%M:%S")
        lines = text.splitlines() or [""]
        formatted = "\n".join(f"[{ts}] {line}" if i == 0 else f"           {line}" for i, line in enumerate(lines))

        def _append():
            self.txt_log.configure(state="normal")
            self.txt_log.insert("end", formatted + "\n")
            self.txt_log.see("end")
            self.txt_log.configure(state="disabled")
        self.after(0, _append)

    def _clear_log(self):
        self.txt_log.configure(state="normal")
        self.txt_log.delete("1.0", "end")
        self.txt_log.configure(state="disabled")

    def _export_log(self):
        content = self.txt_log.get("1.0", "end").strip()
        if not content:
            return
        default_name = f"meitutool_log_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
        path = filedialog.asksaveasfilename(
            defaultextension=".txt",
            initialfile=default_name,
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if path:
            Path(path).write_text(content, encoding="utf-8")
            self.log(f"💾 Đã lưu nhật ký ra file: {path}")

    def _open_cache_dir(self):
        try:
            os.startfile(str(cache_dir()))
        except Exception as e:
            self.log(f"⚠️ Không mở được thư mục cache: {e}")

    def _save_prefs(self):
        self.cfg["try_stack"] = bool(self.var_stack.get())
        self.cfg["extra_skus"] = self.entry_extra_sku.get().strip()
        save_config(self.cfg)

    def _set_status(self, text: str, color: str = "#8c96ac"):
        self.after(0, lambda: self.lbl_status.configure(text=text, text_color=color))

    def _set_info_pill(self, text: str):
        self.after(0, lambda: self.lbl_info_pill.configure(text=text))

    def _set_busy(self, is_busy: bool):
        self.busy = is_busy
        st = "disabled" if is_busy else "normal"

        def _upd():
            for b in self.buttons:
                b.configure(state=st)
            if is_busy:
                self.progress.configure(mode="indeterminate")
                self.progress.start()
            else:
                self.progress.stop()
                self.progress.configure(mode="determinate")
                self.progress.set(0)

        self.after(0, _upd)

    def _detach_hook(self):
        if self.hook_script:
            try:
                self.hook_script.unload()
            except Exception:
                pass
            self.hook_script = None
        if self.hook_sess:
            try:
                self.hook_sess.detach()
            except Exception:
                pass
            self.hook_sess = None
        self.after(0, lambda: self.btn_hook.configure(
            text="3A. Bật HOOK (Mua trong Meitu)",
            fg_color="#db2777",
            hover_color="#be185d",
        ))

    def _on_hook_detached(self, reason, crash):
        """Watchdog: tự cập nhật UI khi app Meitu đóng hoặc session Frida bị ngắt."""
        if self.hook_sess is None:
            return
        self.hook_sess = None
        self.hook_script = None
        self.log(f"⚠️ Hook đã tự ngắt (Meitu đóng hoặc mất kết nối: {reason}).")
        self._set_status("Hook đã ngắt — bấm 3A để bật lại nếu cần", "#f59e0b")
        self.after(0, lambda: self.btn_hook.configure(
            text="3A. Bật HOOK (Mua trong Meitu)",
            fg_color="#db2777",
            hover_color="#be185d",
        ))

    def _init_worker(self):
        try:
            self.worker = MeituWorker(self.log)
            if self.cfg.get("last_device"):
                self.worker.preferred_serial = self.cfg["last_device"]
            self._set_status(f"Sẵn sàng · ADB: {self.worker.adb_path}", "#4bd07f")
            self.log("✅ MeituTool v4 đã sẵn sàng! Đang tự động quét thiết bị, phiên bản App Meitu & tài khoản...")
            self._run("refresh")
        except Exception as e:
            self._set_status(f"Lỗi khởi tạo: {e}", "#ef4444")
            self.log(f"❌ {e}")

    def _selected_device_serial(self) -> str | None:
        val = self.combo_dev.get()
        for d in self.devices:
            if d["label"] == val:
                return d["serial"]
        return None

    def _on_device_changed(self, _=None):
        ser = self._selected_device_serial()
        if ser and self.worker:
            self.worker.preferred_serial = ser
            self.cfg["last_device"] = ser
            save_config(self.cfg)
            self._detach_hook()
            self._run("refresh")

    def _on_account_changed(self, _=None):
        email = self._selected_email()
        if not email:
            return
        self.cfg["last_email"] = email
        save_config(self.cfg)
        self._load_cached_offers_for_email(email)

    def _load_cached_offers_for_email(self, email: str):
        cache_map = self.cfg.get("scan_cache") or {}
        entry = cache_map.get(email.lower())
        if entry and entry.get("items"):
            self.all_presets = [tuple(x) for x in entry["items"]]
            when = entry.get("updated_at", "")
            self.log(f"📦 Đã nạp {len(self.all_presets)} gói từ cache cho [{email}] (quét lúc {when}).")
        else:
            self.all_presets = list(DEFAULT_PRESETS)
        self._apply_offer_filter()

    def _apply_offer_filter(self):
        mode = self.seg_filter.get()
        items = list(self.all_presets)
        if mode == "Chỉ VIP+":
            filtered = [p for p in items if ("VIP+" in p[3] or "SVIP" in p[3] or "svip" in p[0].lower() or "vipplus" in p[0].lower())]
        elif mode == "≥ 1 tháng":
            filtered = [p for p in items if period_days(p[2]) >= 28]
        else:
            filtered = items

        if not filtered:
            filtered = items
            self.log(f"ℹ️ Không có gói nào khớp bộ lọc '{mode}', hiển thị lại toàn bộ.")

        self.filtered_presets = filtered
        labels = [p[3] for p in self.filtered_presets]
        self.combo_offer.configure(values=labels)
        self.combo_offer.set(labels[0])

    def _selected_email(self) -> str:
        val = self.combo_acc.get()
        return val if "@" in val else ""

    def _selected_preset(self):
        cur = self.combo_offer.get()
        for p in self.filtered_presets:
            if p[3] == cur:
                return p
        return self.filtered_presets[0]

    def _toggle_hook(self):
        if self.hook_sess is not None:
            self._detach_hook()
            self.log("⏹ Đã tắt Hook chờ trên Meitu.")
            self._set_status("Đã tắt Hook", "#8c96ac")
            return
        self._run("hook")

    def _parse_extra_skus(self) -> list[str]:
        raw = self.entry_extra_sku.get().strip()
        if not raw:
            return []
        return [x.strip() for x in re.split(r"[,;\s]+", raw) if x.strip()]

    def _run(self, kind: str):
        if self.busy or not self.worker:
            return
        self._save_prefs()
        self._set_busy(True)

        def job():
            try:
                email = self._selected_email()
                pref_ser = self._selected_device_serial()

                if kind == "restart_adb":
                    self._detach_hook()
                    self._set_status("Đang reset ADB server...", "#f59e0b")
                    self.worker.restart_adb_server()
                    kind_after = "refresh"
                elif kind == "restart_meitu":
                    self._detach_hook()
                    self._set_status("Đang mở lại ứng dụng Meitu...", "#3b82f6")
                    self.worker.restart_meitu_app()
                    self._set_status("Đã mở lại Meitu", "#4bd07f")
                    return
                else:
                    kind_after = kind

                if kind_after == "refresh":
                    self._set_status("Đang kiểm tra thiết bị, App Meitu và tài khoản Google...", "#f59e0b")
                    info = self.worker.refresh_overview(preferred_serial=pref_ser)
                    self.last_overview = info
                    self.devices = info.get("devices") or []
                    if self.devices:
                        dev_labels = [d["label"] for d in self.devices]
                        cur_lbl = next((d["label"] for d in self.devices if d["serial"] == info["serial"]), dev_labels[0])
                        self.after(0, lambda: (
                            self.combo_dev.configure(values=dev_labels),
                            self.combo_dev.set(cur_lbl),
                        ))
                        self.cfg["last_device"] = info["serial"]

                    app_ver = (info.get("app_info") or {}).get("version_name") or ""
                    ver_tag = f"v{app_ver} · " if app_ver else ""
                    mt_txt = info.get("meitu_user") or "Khách / Chưa đăng nhập"
                    self._set_info_pill(f"Meitu {ver_tag}{mt_txt}")

                    accs = info["accounts"]
                    if accs:
                        saved_email = self.cfg.get("last_email", "")
                        if info["active_play"] in accs:
                            pick = info["active_play"]
                        elif saved_email in accs:
                            pick = saved_email
                        else:
                            pick = accs[0]
                        self.after(0, lambda: (
                            self.combo_acc.configure(values=accs),
                            self.combo_acc.set(pick),
                            self._load_cached_offers_for_email(pick),
                        ))
                        self._set_status(f"Thiết bị {info['serial']} · CH Play: {info['active_play'] or pick}", "#4bd07f")
                    else:
                        self._set_status("Chưa có tài khoản Google nào trên giả lập", "#f59e0b")
                    save_config(self.cfg)

                elif kind_after == "check_vip":
                    self._set_status("Đang kiểm tra VIP & đối chiếu biên lai Google Play...", "#0f766e")
                    self.worker.connect_device(preferred_serial=pref_ser)
                    self.worker.ensure_root()
                    app_info = self.worker.get_meitu_app_info()
                    mt_txt = self.worker.active_meitu_user() or "Khách / Chưa đăng nhập"
                    ver_tag = f"v{app_info['version_name']} · " if app_info.get("version_name") else ""
                    self._set_info_pill(f"Meitu {ver_tag}{mt_txt}")
                    self.log(f"🔍 Trạng thái App Meitu ({ver_tag.strip(' ·') or 'Meitu'}): {mt_txt}")
                    self.worker.audit_play_purchases()
                    self._set_status(f"Đã kiểm tra VIP & Biên lai · {mt_txt}", "#4bd07f")

                elif kind_after == "switch":
                    if not email:
                        raise RuntimeError("Hãy bấm 'Làm mới DS' và chọn một tài khoản Google trước.")
                    self._detach_hook()
                    self._set_status(f"Đang chuyển CH Play sang {email}...", "#3b82f6")
                    self.worker.switch_play_account(email)
                    self._set_status(f"CH Play đang chọn: {self.worker.active_play_account() or email}", "#4bd07f")

                elif kind_after == "scan":
                    self._detach_hook()
                    self._set_status("Đang quét và xếp hạng các gói Meitu miễn phí...", "#059669")
                    extra_skus = self._parse_extra_skus()
                    items = self.worker.scan_free_offers(target_email=email, extra_skus=extra_skus)
                    if items:
                        self.all_presets = items
                        if email:
                            cache_map = self.cfg.setdefault("scan_cache", {})
                            cache_map[email.lower()] = {
                                "updated_at": datetime.datetime.now().strftime("%d/%m %H:%M"),
                                "items": [list(x) for x in items],
                            }
                            save_config(self.cfg)
                        self.after(0, self._apply_offer_filter)
                        self._set_status(f"Tìm thấy {len(items)} gói miễn phí (đã lưu cache cho nick này)", "#4bd07f")
                    else:
                        self._set_status("Không tìm thấy gói miễn phí nào cho tài khoản này", "#f59e0b")

                elif kind_after in ("hook", "auto_hook"):
                    self._detach_hook()
                    if kind_after == "auto_hook":
                        has_cache = bool(email and (self.cfg.get("scan_cache") or {}).get(email.lower(), {}).get("items"))
                        if not has_cache:
                            self._set_status(f"Auto Hook: đang quét gói miễn phí cho {email or 'nick hiện tại'}...", "#7c3aed")
                            items = self.worker.scan_free_offers(target_email=email, extra_skus=self._parse_extra_skus())
                            if items:
                                self.all_presets = items
                                if email:
                                    cache_map = self.cfg.setdefault("scan_cache", {})
                                    cache_map[email.lower()] = {
                                        "updated_at": datetime.datetime.now().strftime("%d/%m %H:%M"),
                                        "items": [list(x) for x in items],
                                    }
                                    save_config(self.cfg)
                                self.after(0, self._apply_offer_filter)
                    sku, oid, per, lbl = self._selected_preset()
                    self._set_status(f"Đang bật Hook chờ cho {sku}...", "#ec4899")
                    sess, sc, ok = self.worker.prepare_session(
                        "hook", sku, oid, email, self.var_stack.get(), on_detached=self._on_hook_detached
                    )
                    if ok:
                        self.hook_sess = sess
                        self.hook_script = sc
                        self.after(0, lambda: self.btn_hook.configure(
                            text="⏹ Đang HOOK (Bấm để tắt)",
                            fg_color="#059669",
                            hover_color="#047857",
                        ))
                        self._set_status(f"HOOK ĐANG CHẠY ({sku}) — hãy bấm nút Mua VIP trong Meitu!", "#4bd07f")
                    else:
                        try:
                            sess.detach()
                        except Exception:
                            pass
                        self._set_status("Gói này không có 0đ cho nick này — hãy bấm 'Quét gói miễn phí'!", "#ef4444")

                elif kind_after == "launch":
                    self._detach_hook()
                    sku, oid, per, lbl = self._selected_preset()
                    self._set_status(f"Đang mở trực tiếp thanh toán {sku}...", "#3b82f6")
                    sess, sc, ok = self.worker.prepare_session(
                        "launch", sku, oid, email, self.var_stack.get(), on_detached=self._on_hook_detached
                    )
                    if ok:
                        self.hook_sess = sess
                        self.hook_script = sc
                    else:
                        try:
                            sess.detach()
                        except Exception:
                            pass
                    self._set_status("Đã mở bảng thanh toán (giữ kết nối ổn định)" if ok else "Không mở được bảng thanh toán", "#4bd07f" if ok else "#ef4444")

                elif kind_after == "subs":
                    self.worker.open_subscriptions()
                    self._set_status("Đã mở trang Gói thuê bao CH Play", "#4bd07f")
            except Exception as e:
                self.log(f"❌ Lỗi: {e}")
                self._set_status("Có lỗi xảy ra — xem nhật ký bên dưới", "#ef4444")
            finally:
                self._set_busy(False)

        threading.Thread(target=job, daemon=True).start()

    def _on_close(self):
        self._save_prefs()
        self._detach_hook()
        self.destroy()

    def _show_accounts_manager(self):
        win = ctk.CTkToplevel(self)
        win.title("Quản lý Tài khoản Google & Lịch sử gói Meitu")
        win.geometry("760x480")
        win.configure(fg_color="#13161d")
        win.grab_set()

        info = self.last_overview or {}
        accs = info.get("accounts") or []
        active_play = (info.get("active_play") or "").lower()
        purchases = info.get("purchases") or []

        ctk.CTkLabel(
            win,
            text="Tổng quan Tài khoản Google & Gói Meitu trên thiết bị",
            font=("Segoe UI", 14, "bold"),
            text_color="#f472b6",
        ).pack(anchor="w", padx=16, pady=(14, 8))

        scroll = ctk.CTkScrollableFrame(win, fg_color="#0a0d12", corner_radius=10)
        scroll.pack(fill="both", expand=True, padx=16, pady=(0, 14))

        if not accs:
            ctk.CTkLabel(
                scroll,
                text="Chưa có dữ liệu tài khoản. Hãy bấm 'Làm mới DS' trước.",
                font=("Segoe UI", 12.5),
                text_color="#94a3b8",
            ).pack(pady=24)
            return

        for em in accs:
            is_act = em.lower() == active_play
            card = ctk.CTkFrame(scroll, fg_color="#131823", corner_radius=8, border_width=1, border_color="#2563eb" if is_act else "#232936")
            card.pack(fill="x", padx=8, pady=6)

            top_r = ctk.CTkFrame(card, fg_color="transparent")
            top_r.pack(fill="x", padx=12, pady=(8, 4))
            badge = " [ĐANG CHỌN CH PLAY]" if is_act else ""
            ctk.CTkLabel(
                top_r,
                text=f"{em}{badge}",
                font=("Segoe UI", 12.5, "bold"),
                text_color="#60a5fa" if is_act else "#e2e8f0",
            ).pack(side="left")

            def _pick_and_switch(target=em):
                self.combo_acc.set(target)
                self._on_account_changed()
                win.destroy()
                self._run("switch")

            ctk.CTkButton(
                top_r, text="Dùng & Chuyển nick này", width=160, height=26,
                font=("Segoe UI", 11.5, "bold"), fg_color="#2563eb", hover_color="#1d4ed8",
                command=_pick_and_switch,
            ).pack(side="right")

            nick_p = [p for p in purchases if p.get("account", "").lower() == em.lower()]
            if nick_p:
                for p in nick_p:
                    vl = "Còn hạn" if p["alive"] else "Hết hạn"
                    rn = "Đang tự gia hạn" if p["renewing"] else "Đã hủy gia hạn"
                    exp = format_expiry(p["valid"])
                    ctk.CTkLabel(
                        card,
                        text=f"  • {p['productId']} — {vl} · {rn} · Hạn: {exp}",
                        font=("Segoe UI", 11.5),
                        text_color="#4bd07f" if p["alive"] else "#94a3b8",
                    ).pack(anchor="w", padx=12, pady=(0, 4))
            else:
                ctk.CTkLabel(
                    card,
                    text="  • Chưa từng mua gói Meitu nào (Nick sạch)",
                    font=("Segoe UI", 11.5),
                    text_color="#94a3b8",
                ).pack(anchor="w", padx=12, pady=(0, 6))

    def _show_help(self):
        win = ctk.CTkToplevel(self)
        win.title("Hướng dẫn MeituTool v4")
        win.geometry("680x560")
        win.configure(fg_color="#13161d")
        win.grab_set()
        txt = (
            "1. QUẢN LÝ ĐA THIẾT BỊ & TÀI KHOẢN GOOGLE\n"
            "• Nếu mở nhiều giả lập (LDPlayer / MuMu) hoặc cắm nhiều điện thoại, hãy chọn đúng\n"
            "  thiết bị ở ô [Thiết bị ADB] trên cùng.\n"
            "• Chọn nick Google ở Bước 1 → bấm [Chuyển CH Play sang nick này].\n"
            "• Kết quả quét gói của từng nick Google được TỰ ĐỘNG LƯU CACHE để lần sau chọn lại\n"
            "  nick đó không cần quét lại.\n\n"
            "2. CHỌN & LỌC GÓI XỊN NHẤT\n"
            "• Dùng bộ lọc [Tất cả / Chỉ VIP+ / ≥ 1 tháng] để tìm nhanh gói mong muốn.\n"
            "• Có thể nhập thêm SKU tùy chỉnh ở ô bên dưới (vd: vip205, vip210) rồi bấm Quét.\n"
            "  ⭐ VIP+ 1 tháng miễn phí (vip114) — nhiều tính năng AI cao cấp nhất\n"
            "  🔥 VIP 2 tháng miễn phí (vip23) — thời hạn dài nhất\n\n"
            "3. SỬ DỤNG 1-CLICK AUTO HOOK HOẶC 3A\n"
            "• Đăng nhập nick Meitu mới sạch trong app Meitu.\n"
            "• Bấm [⚡ 1-Click Auto Hook] hoặc [3A. Bật HOOK] → đợi báo chữ xanh 🟢 ĐÃ BẬT HOOK.\n"
            "• Vào trang VIP trong app Meitu và bấm nút MUA / DÙNG THỬ bất kỳ.\n"
            "• Tool tự giữ nguyên tài khoản Meitu (obfuscatedAccountId) và tráo sang gói 0đ đã chọn.\n"
            "• Nếu app Meitu bị tắt đột ngột, Hook Watchdog sẽ tự cập nhật trạng thái trên Tool.\n\n"
            "4. HỦY GIA HẠN & QUẢN LÝ LOG\n"
            "• Sau khi trong app Meitu đã hiện VIP, bấm [4. Gói thuê bao (Hủy)] để hủy tự gia hạn.\n"
            "• Dùng [Lưu Log] để xuất nhật ký ra file .txt khi cần kiểm tra lại."
        )
        box = ctk.CTkTextbox(win, fg_color="#0a0d12", text_color="#e8eaf0", font=("Segoe UI", 13), wrap="word")
        box.pack(fill="both", expand=True, padx=14, pady=14)
        box.insert("1.0", txt)
        box.configure(state="disabled")


MeituV3App = MeituV4App
MeituV2App = MeituV4App


if __name__ == "__main__":
    app = MeituV4App()
    app.mainloop()
