#!/usr/bin/env python
#   This file is part of nexdatas - Tango Server for NeXus data writer
#
#    Copyright (C) 2012-2017 DESY, Jan Kotanski <jkotan@mail.desy.de>
#
#    nexdatas is free software: you can redistribute it and/or modify
#    it under the terms of the GNU General Public License as published by
#    the Free Software Foundation, either version 3 of the License, or
#    (at your option) any later version.
#
#    nexdatas is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU General Public License for more details.
#
#    You should have received a copy of the GNU General Public License
#    along with nexdatas.  If not, see <http://www.gnu.org/licenses/>.
# \package test nexdatas
# \file TangoSourceTest.py
# unittests for field Tags running Tango Server
#
import unittest
from unittest.mock import patch, MagicMock
import os
import sys
import random
import struct
import binascii
import time
import json
import math

try:
    import tango
except Exception:
    import PyTango as tango

try:
    import SimpleServerSetUp
except Exception:
    from . import SimpleServerSetUp

try:
    from ProxyHelper import ProxyHelper
except Exception:
    from .ProxyHelper import ProxyHelper


from nxswriter.TangoSource import DataSource
from nxswriter.TangoSource import TangoSource, clientKeys, \
    _getfqdn, defaultTangoHost, shortHost, splitHostPort, deviceTangoHost
import nxswriter.TangoSource as TangoSourceModule
from nxswriter.TangoSource import TgMember
from nxswriter.TangoSource import TgGroup
from nxswriter.TangoSource import TgDevice
from nxswriter.DecoderPool import DecoderPool
from nxswriter.Element import Element
from nxswriter.EField import EField
from nxswriter.DataSourceFactory import DataSourceFactory
from nxswriter.Errors import DataSourceSetupError
from nxswriter.DataSourcePool import DataSourcePool
from nxswriter.Types import Converters

import threading

import _thread as thread

#: (:obj:`bool`) tango bug #213 flag related to EncodedAttributes in python3
PYTG_BUG_213 = False
try:
    PYTGMAJOR, PYTGMINOR, PYTGPATCH = list(
        map(int, tango.__version__.split(".")[:3]))
    if PYTGMAJOR <= 9:
        if PYTGMAJOR == 9:
            if PYTGMINOR < 2:
                PYTG_BUG_213 = True
            elif PYTGMINOR == 2 and PYTGPATCH <= 4:
                PYTG_BUG_213 = True
        else:
            PYTG_BUG_213 = True
except Exception:
    pass


# if 64-bit machione
IS64BIT = (struct.calcsize("P") == 8)


# test pool
class pool(object):

    def __init__(self):
        self.common = {}
        self.lock = threading.Lock()
        self.counter = 0

# test fixture


class TangoSourceClientTest(unittest.TestCase):

    @patch("nxswriter.TangoSource.socket")
    @patch("nxswriter.TangoSource.ProxyTools.proxySetup")
    def test_getData_client_fqdn(self, proxy_setup, socket):
        proxy_setup.return_value.get_db_host.return_value = "db"
        socket.getfqdn.side_effect = lambda host: host + ".example.org"
        ds = TangoSource()
        ds.setup("<datasource><record name='ScalarLong'/>"
                 "<device name='sys/test/1' hostname='alias' port='10000' "
                 "group='__CLIENT__'/></datasource>")

        short = "db:10000/sys/test/1/scalarlong"
        full = "db.example.org:10000/sys/test/1/scalarlong"
        for data, expected in (({full: 42}, 42),
                               ({short: 17}, 17),
                               ({short: 17, full: 42}, 42)):
            with self.subTest(data=data):
                ds.setJSON({"data": data})
                self.assertEqual(ds.getData()["value"], expected)


class TangoSourceClientSourceTest(unittest.TestCase):
    """ <client source="..."/>: a scan value with the key of the client
    source, e.g. of the Sardana pool element, instead of reading the device
    directly, e.g. at INIT or FINAL """

    XML = ("<datasource type='TANGO' name='temp_ap'>"
           "<device name='p08/eurotherm2604/01' member='attribute' "
           "hostname='haspp08mono' port='10000' group='__CLIENT__'/>"
           "<record name='Temperature'/>"
           "<client source='haspp08mono:10000/expchan/"
           "tangoattributectctrl/35/Value'/>"
           "</datasource>")
    POOL = "tango://haspp08mono.desy.de:10000/expchan/" \
        "tangoattributectctrl/35/value"
    OWN = "haspp08mono:10000/p08/eurotherm2604/01/temperature"

    def setUp(self):
        _getfqdn.cache_clear()
        patchers = [
            patch("nxswriter.TangoSource.socket"),
            patch("nxswriter.TangoSource.ProxyTools.proxySetup"),
            patch("nxswriter.TangoSource.TgMember"),
            patch("nxswriter.TangoSource.tango.DeviceProxy", create=True)]
        self.socket, self.proxy_setup, self.member, self.device_proxy = [
            pt.start() for pt in patchers]
        # the database host of the device, without connecting the device
        self.device_proxy.return_value.get_db_host.return_value = \
            "haspp08mono"
        for pt in patchers:
            self.addCleanup(pt.stop)
        self.addCleanup(_getfqdn.cache_clear)
        self.socket.getfqdn.side_effect = lambda host: host + ".desy.de"
        self.proxy_setup.return_value.get_db_host.return_value = \
            "haspp08mono"
        # the value read from the device
        self.member.return_value.getValue.return_value = {"value": 7}

    def source(self, xml=None, streams=None):
        ds = TangoSource(streams=streams)
        ds.setup(xml or self.XML)
        return ds

    def value(self, ds, local, glob=None):
        self.member.return_value.getData.reset_mock()
        ds.setJSON({"data": glob} if glob is not None else None,
                   {"data": local} if local is not None else None)
        return ds.getData()["value"]

    def test_clientKeys(self):
        keys = clientKeys(
            "haspp08mono:10000/expchan/tangoattributectctrl/35/Value")
        for key in (
                "haspp08mono:10000/expchan/tangoattributectctrl/35/Value",
                "haspp08mono:10000/expchan/tangoattributectctrl/35/value",
                "tango://haspp08mono:10000/expchan/"
                "tangoattributectctrl/35/value",
                self.POOL,
                # the device without the attribute
                "tango://haspp08mono.desy.de:10000/expchan/"
                "tangoattributectctrl/35"):
            self.assertIn(key, keys)
        self.assertEqual(len(keys), len(set(keys)))
        # a full host name and tango:// in the source
        keys = clientKeys(
            "tango://haspp08mono.desy.de:10000/motor/omsvme58_exp/4/position")
        self.assertIn("haspp08mono:10000/motor/omsvme58_exp/4/position", keys)
        # no host: the host of the device
        keys = clientKeys("motor/omsvme58_exp/4/Position",
                          "haspp08mono", "10000")
        self.assertIn("tango://haspp08mono.desy.de:10000/motor/omsvme58_exp"
                      "/4/position", keys)
        self.assertIn("motor/omsvme58_exp/4/Position", keys)
        # no host at all
        self.assertEqual(clientKeys("motor/omsvme58_exp/4/Position")[:2],
                         ["motor/omsvme58_exp/4/Position",
                          "tango://motor/omsvme58_exp/4/Position"])

    def test_getData_clientsource(self):
        ds = self.source()
        self.assertEqual(ds.clientsources, [
            "haspp08mono:10000/expchan/tangoattributectctrl/35/Value"])
        for data, expected, read in (
                # scan: the value of the pool element
                ({self.POOL: 42}, 42, False),
                ({self.POOL[8:]: 43}, 43, False),
                # the pool element before the own client key
                ({self.OWN: 17, self.POOL: 42}, 42, False),
                ({self.OWN: 17}, 17, False),
                # INIT/FINAL without a value: the device read directly
                ({}, 7, True),
                ({"other": 1}, 7, True)):
            with self.subTest(data=data):
                self.assertEqual(self.value(ds, data), expected)
                self.assertEqual(
                    self.member.return_value.getData.called, read)

    def test_step_before_global(self):
        ds = self.source()
        # a static value of the global data does not hide the step value
        self.assertEqual(self.value(ds, {self.OWN: 17}, {self.POOL: 1.0}), 17)
        self.assertEqual(
            self.value(ds, {self.POOL[8:]: 3}, {self.POOL: 1.0}), 3)
        # the global value without a step value
        self.assertEqual(self.value(ds, {}, {self.POOL: 1.0}), 1.0)

    def test_device_key(self):
        ds = self.source()
        self.assertEqual(self.value(ds, {self.POOL.rpartition("/")[0]: 4}), 4)

    def test_nan_value(self):
        # a scan value of a scalar float field: the device is not read
        ds = self.source()
        self.assertTrue(ds.nanvalues)
        self.assertTrue(math.isnan(
            self.value(ds, {self.POOL: float("nan")}, {self.POOL: 1.0})))
        self.assertFalse(self.member.return_value.getData.called)

    def test_nan_of_fields(self):
        # NaN is a value only of scalar float fields
        for dtype, rank, lengths, expected in (
                ("float64", "0", {}, True), ("float32", "0", {}, True),
                ("float64", "1", {"1": "1"}, True),
                ("float64", "1", {"1": "1024"}, False),
                ("float64", "1", {}, False),
                ("float64", "1", {"1": None}, False),
                ("int32", "0", {}, False), ("bool", "0", {}, False),
                ("string", "0", {}, False)):
            with self.subTest(dtype=dtype, rank=rank, lengths=lengths):
                field = EField({"name": "f"}, None)
                field.rank = rank
                field.lengths = lengths
                field.h5Object = MagicMock(dtype=dtype)
                field.source = self.source()
                field.source.setJSON({}, {"data": {self.POOL: float("nan")}})
                self.member.return_value.getData.reset_mock()
                field.run()
                self.assertEqual(field.source.nanvalues, expected)
                self.assertEqual(
                    self.member.return_value.getData.called, not expected)

    def test_source_without_port(self):
        keys = clientKeys("haspp08mono/expchan/ctrl/35/value")
        self.assertIn(
            "tango://haspp08mono.desy.de:10000/expchan/ctrl/35/value", keys)
        self.assertFalse(any(key.count("haspp08mono") > 1 for key in keys))

    def test_group_warning(self):
        streams = MagicMock()
        self.source(self.XML.replace("__CLIENT__", "g1"), streams=streams)
        self.assertIn("its group g1", streams.warn.call_args[0][0])

    def test_placeholders(self):
        ds = self.source()
        ds.nanvalues = False
        # failed reads of the scan: the next key or the device
        self.assertEqual(self.value(ds, {self.POOL: float("nan")}), 7)
        self.assertTrue(self.member.return_value.getData.called)
        self.assertEqual(self.value(ds, {self.POOL: None, self.OWN: 17}), 17)
        # strings, e.g. value references, are passed on
        self.assertEqual(self.value(ds, {self.POOL: "h5file://f.h5::/d"}),
                         "h5file://f.h5::/d")

    def test_conversion_warning(self):
        streams = MagicMock()
        ds = self.source(streams=streams)
        self.assertEqual(self.value(ds, {self.POOL: {"a": 1}}), 7)
        self.assertTrue(self.member.return_value.getData.called)
        self.assertTrue(streams.warn.called)
        self.assertIn(self.POOL, streams.warn.call_args[0][0])

    def test_source_without_host(self):
        ds = self.source(self.XML.replace(
            "source='haspp08mono:10000/", "source='"))
        self.assertEqual(self.value(ds, {self.POOL: 5}), 5)

    def test_without_client_group(self):
        # the client source works also without the __CLIENT__ group
        ds = self.source(self.XML.replace(" group='__CLIENT__'", ""))
        self.assertEqual(self.value(ds, {self.POOL: 5}), 5)

    def test_no_eager_device_and_group(self):
        ds = self.source(self.XML.replace("__CLIENT__", "g1"))
        # no connection in setup and no tango group
        self.proxy_setup.assert_not_called()
        self.assertIsNone(ds.group)
        self.assertEqual(self.value(ds, {self.POOL: 5}), 5)
        self.proxy_setup.assert_not_called()
        # the device connected and read only without a scan value
        self.assertEqual(self.value(ds, {}), 7)
        self.proxy_setup.assert_called()
        # without a client source as before
        self.proxy_setup.reset_mock()
        ds = self.source(self.XML.replace("__CLIENT__", "g1").replace(
            "<client source='haspp08mono:10000/expchan/"
            "tangoattributectctrl/35/Value'/>", ""))
        self.proxy_setup.assert_called()
        self.assertEqual(ds.group, "g1")

    def test_fqdn_cached(self):
        self.source()
        self.source()
        calls = [c for c in self.socket.getfqdn.call_args_list
                 if c[0][0] == "haspp08mono"]
        # once in clientKeys, the own client keys as before in setup
        self.assertLessEqual(len(calls), 3)
        self.socket.getfqdn.reset_mock()
        clientKeys("haspp08mono:10000/a/b/c/d")
        clientKeys("haspp08mono:10000/a/b/c/e")
        self.socket.getfqdn.assert_not_called()

    def test_client_group_without_hostname(self):
        # __CLIENT__ with a port and no hostname: the default tango host
        with patch.dict(os.environ, {"TANGO_HOST": "haspp08mono:10000"}):
            ds = self.source(self.XML.replace("hostname='haspp08mono' ", ""))
        self.assertEqual(ds.client, "haspp08mono:10000/p08/eurotherm2604/"
                         "01/temperature")
        self.assertEqual(self.value(ds, {self.OWN: 17}), 17)
        self.assertEqual(self.value(ds, {self.POOL: 5}), 5)

    def test_device_key_of_value_attributes_only(self):
        # the device key is the value of the pool element, not of other
        # attributes
        device = self.POOL.rpartition("/")[0]
        ds = self.source(self.XML.replace("35/Value", "35/IntegrationTime"))
        self.assertEqual(self.value(ds, {device: 1234}), 7)
        self.assertTrue(self.member.return_value.getData.called)
        self.assertEqual(
            self.value(ds, {device: 1234, device + "/integrationtime": 0.1}),
            0.1)
        for attr in ("Value", "Position"):
            self.assertIn(device, clientKeys(self.POOL.replace(
                "value", attr)))
        self.assertNotIn(device, clientKeys(self.POOL.replace(
            "value", "IntegrationTime")))

    def test_failed_step_not_global(self):
        # a failed read of the step: the device, not the older global value
        ds = self.source()
        ds.nanvalues = False
        self.assertEqual(
            self.value(ds, {self.POOL: float("nan")}, {self.POOL: 1.0}), 7)
        self.assertTrue(self.member.return_value.getData.called)
        # the own keys of the datasource as before: the global value
        self.assertEqual(self.value(ds, {self.POOL: None}, {self.OWN: 1.0}),
                         1.0)
        self.assertEqual(self.value(ds, {self.OWN: None}, {self.OWN: 2.0}),
                         2.0)
        # a failed own key does not hide the global client source value
        self.assertEqual(self.value(ds, {self.OWN: None}, {self.POOL: 3.0}),
                         3.0)

    def test_failed_step_of_failed_device(self):
        # the device not available as well: an error, and the next read
        # after ten durations of a slow one
        member = self.member.return_value
        now = time.time()
        for duration, reads in (
                # at once: read again in each step
                (0.0, ((0, True), (1, True), (2, True))),
                # timeouts: 30 s
                (3.0, ((0, True), (10, False), (32, False), (34, True))),
                # at most a minute
                (20.0, ((0, True), (70, False), (81, True)))):
            for value in (None, float("nan")):
                ds = self.source()
                ds.nanvalues = False
                with patch("nxswriter.TangoSource.time.time") as tm:
                    def read(proxy):
                        tm.return_value += duration
                        raise RuntimeError("timeout")
                    member.getData.side_effect = read
                    for delay, called in reads:
                        with self.subTest(duration=duration, value=value,
                                          delay=delay):
                            tm.return_value = now + delay
                            member.getData.reset_mock()
                            with self.assertRaisesRegex(
                                    DataSourceSetupError,
                                    "failed scan value"):
                                self.value(ds, {self.POOL: value})
                            self.assertEqual(member.getData.called, called)
                    # a scan value is still taken, and the device read
                    # when it is available again
                    self.assertEqual(self.value(ds, {self.POOL: 5}), 5)
                    member.getData.side_effect = None
                    tm.return_value = now + 500
                    self.assertEqual(self.value(ds, {self.POOL: value}), 7)
        # never waited for the device
        self.proxy_setup.assert_not_called()

    def test_failed_step_without_proxy(self):
        # one ping of a device which is not connected
        self.device_proxy.side_effect = RuntimeError("no database")
        self.proxy_setup.return_value = None
        ds = self.source()
        self.assertRaises(DataSourceSetupError, self.value, ds,
                          {self.POOL: None})
        self.assertEqual(self.proxy_setup.call_args[1]["maxcount"], 1)

    def test_full_host_of_other_domain(self):
        # not the host with the same short name in the local domain
        keys = clientKeys("exp1.other.org:10000/motor/ctrl/1/position")
        self.assertIn(
            "tango://exp1.other.org:10000/motor/ctrl/1/position", keys)
        self.assertFalse(any("exp1.desy.de" in key for key in keys))
        # a short name as before
        keys = clientKeys("exp1:10000/motor/ctrl/1/position")
        self.assertIn(
            "tango://exp1.desy.de:10000/motor/ctrl/1/position", keys)

    def test_ipv6_hostname(self):
        # the hostname of the device in brackets
        xml = self.XML.replace("hostname='haspp08mono'",
                               "hostname='[fd00::1]'").replace(
            "source='haspp08mono:10000/", "source='")
        for dbhost in ("fd00::1", "[fd00::1]", RuntimeError("no proxy")):
            with self.subTest(dbhost=dbhost):
                self.device_proxy.return_value.get_db_host.side_effect = \
                    [dbhost]
                with patch.dict(os.environ, {"TANGO_HOST": "other:10000"}):
                    ds = self.source(xml)
                self.assertEqual(
                    ds.device, "[fd00::1]:10000/p08/eurotherm2604/01")
                self.assertEqual(self.value(ds, {
                    "tango://[fd00::1]:10000/expchan/tangoattributectctrl/"
                    "35/value": 5}), 5)
                # the own key
                self.assertEqual(ds.client, "[fd00::1]:10000/p08/"
                                 "eurotherm2604/01/temperature")
                self.assertEqual(ds.fullclient, ds.client)

    def test_default_hosts_only_if_needed(self):
        with patch("nxswriter.TangoSource.defaultTangoHosts",
                   return_value=[("haspp08mono", "10000")]) as dth:
            self.source()
            dth.assert_not_called()
            self.source(self.XML.replace(
                "source='haspp08mono:10000/", "source='"))
            dth.assert_called()

    def test_no_extra_proxy_without_client(self):
        # a __CLIENT__ datasource without a client tag and a failed proxy:
        # the hostname as before, no further connection
        self.proxy_setup.return_value = None
        ds = self.source(self.XML.replace(
            "<client source='haspp08mono:10000/expchan/"
            "tangoattributectctrl/35/Value'/>", "").replace(
                "hostname='haspp08mono'", "hostname='haso111'"))
        self.device_proxy.assert_not_called()
        self.assertEqual(ds.client, "haso111:10000/p08/eurotherm2604/01/"
                         "temperature")

    def test_failed_database_lookup_retried(self):
        env = dict(os.environ)
        env.pop("TANGO_HOST", None)
        TangoSourceModule._DBHOST.clear()
        self.addCleanup(TangoSourceModule._DBHOST.clear)
        now = time.time()
        with patch.dict(os.environ, env, clear=True), \
                patch("nxswriter.TangoSource.PYTANGO_AVAILABLE", True), \
                patch("nxswriter.TangoSource.time.time") as tm, \
                patch("nxswriter.TangoSource.tango.Database",
                      create=True) as db:
            db.side_effect = [RuntimeError("no database"), MagicMock(
                get_db_host=MagicMock(return_value="haspp08db"),
                get_db_port=MagicMock(return_value="10000"))]
            tm.return_value = now
            self.assertEqual(defaultTangoHost(), (None, None))
            tm.return_value = now + 30
            self.assertEqual(defaultTangoHost(), (None, None))
            tm.return_value = now + 61
            self.assertEqual(defaultTangoHost(), ("haspp08db", "10000"))
            tm.return_value = now + 5000
            self.assertEqual(defaultTangoHost(), ("haspp08db", "10000"))
        self.assertEqual(db.call_count, 2)

    def test_source_without_host_of_default_host(self):
        # a device of another tango host: the keys also of the default one
        xml = self.XML.replace("hostname='haspp08mono'",
                               "hostname='otherhost'").replace(
            "source='haspp08mono:10000/", "source='")
        with patch.dict(os.environ, {"TANGO_HOST": "haspp08mono:10000"}):
            ds = self.source(xml)
        self.assertEqual(self.value(ds, {self.POOL: 5}), 5)
        other = self.POOL.replace("haspp08mono.desy.de", "otherhost")
        self.assertEqual(self.value(ds, {other: 6}), 6)

    def test_unusable_value_warning(self):
        # values which _getJSONData does not convert are also reported
        streams = MagicMock()
        ds = self.source(streams=streams)
        self.assertEqual(self.value(ds, {self.POOL: [[[[1]]]]}), 7)
        self.assertTrue(streams.warn.called)
        self.assertIn(self.POOL, streams.warn.call_args[0][0])

    def test_ipv6_hosts(self):
        self.socket.getfqdn.reset_mock()
        keys = clientKeys("tango://[fd00::1]:10000/expchan/ctrl/35/value")
        self.assertIn("[fd00::1]:10000/expchan/ctrl/35/value", keys)
        self.assertIn("tango://[fd00::1]:10000/expchan/ctrl/35", keys)
        self.assertFalse(any("[fd00:" in key and "[fd00::1]" not in key
                             for key in keys))
        self.socket.getfqdn.assert_not_called()
        self.assertEqual(splitHostPort("[fd00::1]:10000"),
                         ("fd00::1", "10000"))
        self.assertEqual(splitHostPort("haspp08:10000"), ("haspp08", "10000"))
        self.assertEqual(
            deviceTangoHost("tango://[fd00::1]:10001/p08/a/b"),
            ("fd00::1", "10001"))
        # a source without host and an IPv6 default host
        keys = clientKeys("expchan/ctrl/35/value", "fd00::2", "10000")
        self.assertIn("[fd00::2]:10000/expchan/ctrl/35/value", keys)

    def test_fqdn_cache_eviction(self):
        _getfqdn.cache_clear()
        now = time.time()
        with patch.object(TangoSourceModule, "FQDN_CACHE_SIZE", 2), \
                patch("nxswriter.TangoSource.time.time") as tm:
            for i, host in enumerate(("ha", "hb", "hc")):
                tm.return_value = now + i
                _getfqdn(host)
            # only the oldest name evicted
            self.assertEqual(sorted(TangoSourceModule._FQDNS), ["hb", "hc"])
            self.socket.getfqdn.reset_mock()
            tm.return_value = now + 3
            _getfqdn("hb")
            self.socket.getfqdn.assert_not_called()

    def test_source_and_device_without_host(self):
        # neither the source nor the device has a host: the default host
        xml = self.XML.replace(
            "hostname='haspp08mono' port='10000' ", "").replace(
                "source='haspp08mono:10000/", "source='")
        with patch.dict(os.environ, {"TANGO_HOST": "haspp08mono:10000"}):
            ds = self.source(xml)
        self.assertEqual(self.value(ds, {self.POOL: 5}), 5)
        self.assertFalse(self.member.return_value.getData.called)
        # another tango host
        with patch.dict(os.environ, {"TANGO_HOST": "haspp08other:10000"}):
            ds = self.source(xml)
        self.assertEqual(self.value(ds, {self.POOL: 5}), 7)

    def test_hostname_without_port(self):
        # the device of the default tango host is read: its keys
        xml = self.XML.replace(" port='10000'", "").replace(
            "source='haspp08mono:10000/", "source='")
        with patch.dict(os.environ, {"TANGO_HOST": "haspp08other:10000"}):
            ds = self.source(xml)
        self.assertEqual(ds.device, "p08/eurotherm2604/01")
        self.assertEqual(self.value(ds, {self.POOL: 5}), 7)
        other = self.POOL.replace("haspp08mono", "haspp08other")
        self.assertEqual(self.value(ds, {other: 6}), 6)

    def test_unusable_value_next_key(self):
        # a value which cannot be used: the next key
        streams = MagicMock()
        ds = self.source(streams=streams)
        self.assertEqual(self.value(ds, {self.POOL: {"a": 1}, self.OWN: 17}),
                         17)
        self.assertFalse(self.member.return_value.getData.called)
        self.assertTrue(streams.warn.called)

    def test_error_without_scan_value(self):
        # a device which is not defined: no proxy in setup
        self.device_proxy.side_effect = RuntimeError("not defined")
        self.proxy_setup.return_value = None
        ds = self.source()
        with self.assertRaises(DataSourceSetupError) as cm:
            self.value(ds, {})
        self.assertIn("no scan value", str(cm.exception))

    def test_failed_fqdn_short_cached(self):
        _getfqdn.cache_clear()
        names = iter(["haspp08x", "haspp08x.desy.de"])
        self.socket.getfqdn.side_effect = lambda host: next(names)
        now = time.time()
        with patch("nxswriter.TangoSource.time.time") as tm:
            # the name itself, e.g. a failed lookup, for a short time
            tm.return_value = now
            self.assertEqual(_getfqdn("haspp08x"), "haspp08x")
            tm.return_value = now + 30
            self.assertEqual(_getfqdn("haspp08x"), "haspp08x")
            tm.return_value = now + 61
            self.assertEqual(_getfqdn("haspp08x"), "haspp08x.desy.de")
            # a found name for an hour
            tm.return_value = now + 3000
            self.assertEqual(_getfqdn("haspp08x"), "haspp08x.desy.de")
        self.assertEqual(self.socket.getfqdn.call_count, 2)

    def test_device_name_with_host(self):
        # the tango host of the device name for a source without host
        xml = self.XML.replace(
            "name='p08/eurotherm2604/01' member='attribute' "
            "hostname='haspp08mono' port='10000'",
            "name='haspp08mono:10000/p08/eurotherm2604/01' "
            "member='attribute'").replace(
                "source='haspp08mono:10000/", "source='").replace(
                    " group='__CLIENT__'", "")
        with patch.dict(os.environ, {"TANGO_HOST": "haspp08other:10000"}):
            ds = self.source(xml)
        self.assertEqual(self.value(ds, {self.POOL: 5}), 5)
        self.assertFalse(self.member.return_value.getData.called)

    def test_connection_error_without_scan_value(self):
        self.device_proxy.side_effect = RuntimeError("not defined")
        self.proxy_setup.side_effect = RuntimeError("device not defined")
        ds = self.source()
        with self.assertRaises(DataSourceSetupError) as cm:
            self.value(ds, {})
        self.assertIn("no scan value", str(cm.exception))
        self.assertIn("device not defined", str(cm.exception))

    def test_retry_error_without_scan_value(self):
        # the read fails and the retry cannot connect: a clear error
        self.member.return_value.getData.side_effect = RuntimeError("down")
        for proxy in (True, False):
            with self.subTest(proxy_of_setup=proxy):
                self.device_proxy.side_effect = \
                    None if proxy else RuntimeError("not defined")
                # the first connect, if no proxy of setup, then the retry
                self.proxy_setup.side_effect = \
                    [RuntimeError("device not exported")] if proxy else \
                    [MagicMock(), RuntimeError("device not exported")]
                ds = self.source()
                with self.assertRaises(DataSourceSetupError) as cm:
                    self.value(ds, {})
                self.assertIn("no scan value", str(cm.exception))
                self.assertIn("device not exported", str(cm.exception))

    def test_setup_proxy_kept(self):
        # the proxy of the database host is used for the read
        ds = self.source()
        self.assertEqual(self.device_proxy.call_count, 1)
        # no polled values
        self.device_proxy.return_value.set_source.assert_called_once_with(
            TangoSourceModule.tango.DevSource.DEV)
        self.assertEqual(self.value(ds, {}), 7)
        self.proxy_setup.assert_not_called()
        self.assertEqual(self.device_proxy.call_count, 1)

    def test_unusable_step_value_not_global(self):
        # an unusable step value of the client source: the device, not the
        # older global value; the warning once per key
        streams = MagicMock()
        ds = self.source(streams=streams)
        for _ in range(3):
            self.assertEqual(
                self.value(ds, {self.POOL: {"a": 1}}, {self.POOL: 1.0}), 7)
        self.assertEqual(streams.warn.call_count, 1)

    def test_several_default_hosts(self):
        # all hosts of TANGO_HOST
        xml = self.XML.replace(
            "hostname='haspp08mono' port='10000' ", "").replace(
                "source='haspp08mono:10000/", "source='")
        with patch.dict(os.environ,
                        {"TANGO_HOST": "haspp08a:10000,haspp08mono:10000"}):
            self.assertEqual(TangoSourceModule.defaultTangoHosts(),
                             [("haspp08a", "10000"),
                              ("haspp08mono", "10000")])
            ds = self.source(xml)
        self.assertEqual(self.value(ds, {self.POOL: 5}), 5)

    def test_own_key_of_database_host(self):
        # the own key with the database host, without connecting the device
        self.device_proxy.return_value.get_db_host.return_value = \
            "haspp08db.desy.de"
        ds = self.source(self.XML.replace("hostname='haspp08mono'",
                                          "hostname='alias'"))
        self.assertEqual(ds.client, "haspp08db:10000/p08/eurotherm2604/01/"
                         "temperature")
        self.proxy_setup.assert_not_called()
        self.assertEqual(
            self.value(ds, {"haspp08db:10000/p08/eurotherm2604/01/"
                            "temperature": 11}), 11)

    def test_ip_hosts(self):
        self.socket.getfqdn.reset_mock()
        keys = clientKeys("192.168.1.5:10000/expchan/ctrl/1/value")
        self.assertIn("192.168.1.5:10000/expchan/ctrl/1/value", keys)
        self.assertFalse(any(key.startswith(("192:", "tango://192:"))
                             for key in keys))
        self.socket.getfqdn.assert_not_called()
        self.assertEqual(shortHost("192.168.1.5"), "192.168.1.5")
        self.assertEqual(shortHost("haspp08.desy.de"), "haspp08")

    def test_default_tango_host(self):
        for value, expected in (
                ("haspp08mono:10000", ("haspp08mono", "10000")),
                ("haspp08mono", ("haspp08mono", "10000")),
                ("h1:10001,h2:10000", ("h1", "10001")),
                (":10000", (None, None))):
            with self.subTest(value=value):
                with patch.dict(os.environ, {"TANGO_HOST": value}):
                    self.assertEqual(defaultTangoHost(), expected)
        # the tango database looked up once
        env = dict(os.environ)
        env.pop("TANGO_HOST", None)
        TangoSourceModule._DBHOST.clear()
        self.addCleanup(TangoSourceModule._DBHOST.clear)
        with patch.dict(os.environ, env, clear=True), \
                patch("nxswriter.TangoSource.PYTANGO_AVAILABLE", True), \
                patch("nxswriter.TangoSource.tango.Database",
                      create=True) as db:
            db.return_value.get_db_host.return_value = "haspp08db"
            db.return_value.get_db_port.return_value = "10000"
            self.assertEqual(defaultTangoHost(), ("haspp08db", "10000"))
            self.assertEqual(defaultTangoHost(), ("haspp08db", "10000"))
        self.assertEqual(db.call_count, 1)


class TangoSourceTest(unittest.TestCase):

    # constructor
    # \param methodName name of the test method

    def __init__(self, methodName):
        unittest.TestCase.__init__(self, methodName)

        self._simps = SimpleServerSetUp.SimpleServerSetUp()
        self._simps2 = SimpleServerSetUp.SimpleServerSetUp(
            "stestp09/testss/s2r228", "S2")

        self._tfname = "doc"
        self._fname = "test.h5"
        self._nxDoc = None
        self._eDoc = None
        self._fattrs = {"short_name": "test", "units": "m"}
        self._gname = "testDoc"
        self._gtype = "NXentry"

        self._bint = "int64" if IS64BIT else "int32"
        self._buint = "uint64" if IS64BIT else "uint32"
        self._bfloat = "float64" if IS64BIT else "float32"

        try:
            self.__seed = int(binascii.hexlify(os.urandom(16)), 16)
        except NotImplementedError:
            self.__seed = int(time.time() * 256)  # use fractional seconds

        self.__rnd = random.Random(self.__seed)

        self._dbhost = None
        self._dbport = None

    # test starter
    # \brief Common set up
    def setUp(self):
        self._simps.setUp()
        self._simps2.setUp()
        self._dbhost = self._simps.dp.get_db_host()
        self._dbport = self._simps.dp.get_db_port()
        # file handle
        print("SEED = %s" % self.__seed)

    # test closer
    # \brief Common tear down
    def tearDown(self):
        self._simps2.tearDown()
        self._simps.tearDown()

    # Exception tester
    # \param exception expected exception
    # \param method called method
    # \param args list with method arguments
    # \param kwargs dictionary with method arguments
    def myAssertRaise(self, exception, method, *args, **kwargs):
        try:
            error = False
            method(*args, **kwargs)
        except Exception:
            error = True
        self.assertEqual(error, True)

    # constructor test
    # \brief It tests default settings
    def test_constructor_default(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        ds = TangoSource()
        self.assertTrue(isinstance(ds, DataSource))
        self.assertTrue(isinstance(ds.member, TgMember))
        self.assertEqual(ds.member.name, None)
        self.assertEqual(ds.member.memberType, 'attribute')
        self.assertEqual(ds.member.encoding, None)
        self.assertEqual(ds.device, None)
        self.assertEqual(ds.group, None)

    # __str__ test
    # \brief It tests default settings
    def test_str_default(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        dname = 'writer'
        device = 'p09/tdw/r228'
        mtype = 'attribute'
        ds = TangoSource()
        self.assertTrue(isinstance(ds, DataSource))
        self.assertEqual(ds.__str__(), " TANGO Device %s : %s (%s)" %
                         (None, None, "attribute"))

        ds.device = device
        ds.member.name = None
        ds.memberType = None
        self.assertEqual(ds.__str__(), " TANGO Device %s : %s (%s)" %
                         (device, None, "attribute"))

        ds.device = None
        ds.member.name = dname
        ds.memberType = None
        self.assertEqual(ds.__str__(), " TANGO Device %s : %s (%s)" %
                         (None, dname, "attribute"))

        ds.device = None
        ds.member.name = None
        ds.memberType = mtype
        self.assertEqual(
            ds.__str__(), " TANGO Device %s : %s (%s)" % (None, None, mtype))

        ds.device = device
        ds.member.name = dname
        ds.memberType = mtype
        self.assertEqual(ds.__str__(), " TANGO Device %s : %s (%s)" %
                         (device, dname, mtype))

    # Data check
    # \brief It check the source Data
    # \param data  tested data
    # \param format data format
    # \param value data value
    # \param ttype data Tango type
    # \param shape data shape
    # \param shape data shape
    # \param encoding data encoding
    # \param encoding data encoding
    # \param decoders data decoders
    # \param error data error
    def checkData(self, data, format, value, ttype, shape, encoding=None,
                  decoders=None, error=0):
        self.assertEqual(data["rank"], format)
        self.assertEqual(data["tangoDType"], ttype)
        self.assertEqual(data["shape"], shape)
        if encoding is not None:
            self.assertEqual(data["encoding"], encoding)
        if decoders is not None:
            self.assertEqual(data["decoders"], decoders)
        if format == 'SCALAR':
            if error:
                self.assertTrue(abs(data["value"] - value) <= error)
            else:
                self.assertEqual(data["value"], value)
        elif format == 'SPECTRUM':
            self.assertEqual(len(data["value"]), len(value))
            for i in range(len(value)):
                if error:
                    self.assertTrue(abs(data["value"][i] - value[i]) <= error)
                else:
                    self.assertEqual(data["value"][i], value[i])
        else:
            self.assertEqual(len(data["value"]), len(value))
            for i in range(len(value)):
                self.assertEqual(len(data["value"][i]), len(value[i]))
                for j in range(len(value[i])):
                    if error:
                        self.assertTrue(
                            abs(data["value"][i][j] - value[i][j]) <= error)
                    else:
                        self.assertEqual(data["value"][i][j], value[i][j])

    # setup test
    # \brief It tests default settings
    def test_setup_default(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        dname = 'writer'
        device = 'stestp09/testss/s1r228'
        ctype = 'command'
        atype = 'attribute'
        host = self._dbhost
        port = '10000'
        encoding = 'UTF8'
        group = 'common_motors'

        ds = TangoSource()
        self.assertTrue(isinstance(ds, DataSource))
        self.myAssertRaise(DataSourceSetupError, ds.setup, "<datasource/>")

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        self.myAssertRaise(
            DataSourceSetupError, ds.setup,
            "<datasource> <device name='%s'/> </datasource>" % device)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        self.myAssertRaise(
            DataSourceSetupError, ds.setup,
            "<datasource> <record name='%s'/> </datasource>" % dname)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        self.myAssertRaise(
            DataSourceSetupError, ds.setup,
            "<datasource> <record/>  <device/> </datasource>")
        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        ds.setup(
            "<datasource> <record name='%s'/> <device name='%s'/> "
            "</datasource>" %
            (dname, device))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        ds.setup(
            "<datasource> <record name='%s'/> "
            "<device name='%s' member ='%s'/> </datasource>" %
            (dname, device, ctype))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.member.memberType, ctype)
        self.assertEqual(ds.member.encoding, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.setup("<datasource> <record name='%s'/> "
                 "<device name='%s' member ='%s'/> </datasource>" %
                 (dname, device, 'strange'))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        ds.setup("<datasource> <record name='%s'/> "
                 "<device name='%s' hostname='%s'/> </datasource>" %
                 (dname, device, host))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None

        ds.setup("<datasource> <record name='%s'/> "
                 "<device name='%s' hostname='%s' port='%s'/> </datasource>" %
                 (dname, device, host, port))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, "%s:%s/%s" % (host, port, device))
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.member.encoding, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.member.encoding = None
        ds.group = None
        ds.setup("<datasource> <record name='%s'/> "
                 "<device name='%s' encoding='%s'/> </datasource>" %
                 (dname, device, encoding))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, encoding)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.member.encoding = None
        ds.setup("<datasource> <record name='%s'/> "
                 "<device name='%s' encoding='%s' group= '%s'/> "
                 "</datasource>" %
                 (dname, device, encoding, group))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.group, group)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, encoding)

    # setup test
    # \brief It tests default settings
    def test_setup_client_default(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        dname = 'Writer'
        device = 'stestp09/testss/s1r228'
        wdevice = 'wtestp09/testss/s1r228'
        ctype = 'command'
        atype = 'attribute'
        host = self._dbhost
        port = '10000'
        encoding = 'UTF8'
        # group = 'common_motors'

        ds = TangoSource()
        self.assertTrue(isinstance(ds, DataSource))
        self.myAssertRaise(DataSourceSetupError, ds.setup, "<datasource/>")

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        self.myAssertRaise(
            DataSourceSetupError, ds.setup,
            "<datasource> <device name='%s' group='__CLIENT__'/> "
            "</datasource>" % device)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        self.myAssertRaise(
            DataSourceSetupError, ds.setup,
            "<datasource> <record name='%s' group='__CLIENT__'/> "
            "</datasource>" % dname)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        self.myAssertRaise(
            DataSourceSetupError, ds.setup,
            "<datasource> <record/>  <device group='__CLIENT__'/> "
            "</datasource>")
        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        ds.setup(
            "<datasource> <record name='%s'/> <device name='%s' "
            "group='__CLIENT__'/> </datasource>" %
            (dname, device))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        ds.setup(
            "<datasource> <record name='%s'/> <device name='%s' "
            "member ='%s' group='__CLIENT__'/> </datasource>" %
            (dname, device, ctype))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.member.memberType, ctype)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.member.encoding, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.setup(
            "<datasource> <record name='%s'/> <device name='%s' "
            "member ='%s' group='__CLIENT__'/> </datasource>" %
            (dname, device, 'strange'))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.client, None)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.group = None
        ds.setup("<datasource> <record name='%s'/> <device name='%s' "
                 "hostname='%s' group='__CLIENT__'/> </datasource>" %
                 (dname, device, host))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None

        ds.setup("<datasource> <record name='%s'/> <device name='%s' "
                 "hostname='%s' port='%s' group='__CLIENT__'/> </datasource>" %
                 (dname, device, host, port))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, "%s:%s/%s" % (host, port, device))
        try:
            self.assertEqual(
                ds.client, "%s:%s/%s/%s" %
                (host, port, device, dname.lower()))
        except Exception:
            self.assertEqual(
                ds.client, "%s:%s/%s/%s" % (
                    host.split(".")[0], port, device, dname.lower()))

        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None

        ds.setup("<datasource> <record name='%s'/> <device name='%s' "
                 "hostname='%s' port='%s' group='__CLIENT__'/> </datasource>" %
                 (dname, device, host, port))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, "%s:%s/%s" % (host, port, device))
        try:
            self.assertEqual(ds.client, "%s:%s/%s/%s" %
                             (host, port, device, dname.lower()))
        except Exception:
            self.assertEqual(ds.client, "%s:%s/%s/%s" %
                             (host.split(".")[0], port, device, dname.lower()))
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, None)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.member.encoding = None
        ds.group = None
        ds.setup("<datasource> <record name='%s'/> <device name='%s' "
                 "encoding='%s' group='__CLIENT__'/> </datasource>" %
                 (dname, device, encoding))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        try:
            self.assertEqual(ds.client, "%s:%s/%s/%s" %
                             (host, port, device, dname.lower()))
        except Exception:
            self.assertEqual(ds.client, "%s:%s/%s/%s" %
                             (host.split('.')[0], port, device, dname.lower()))
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, encoding)
        self.assertEqual(ds.group, None)

        ds.device = None
        ds.member.name = None
        ds.member.memberType = None
        ds.member.encoding = None
        ds.setup("<datasource> <record name='%s'/> <device name='%s' "
                 "encoding='%s' group='__CLIENT__'/> </datasource>" %
                 (dname, device, encoding))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, device)
        try:
            self.assertEqual(ds.client, "%s:%s/%s/%s" %
                             (host, port, device, dname.lower()))
        except Exception:
            self.assertEqual(ds.client, "%s:%s/%s/%s" %
                             (host.split('.')[0], port, device, dname.lower()))

        self.assertEqual(ds.group, None)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, encoding)

        ds.device = None
        ds.client = None
        ds.member.name = None
        ds.member.memberType = None
        ds.member.encoding = None
        ds.setup("<datasource> <record name='%s'/> <device name='%s' "
                 "encoding='%s' group='__CLIENT__'/> </datasource>" %
                 (dname, wdevice, encoding))
        self.assertEqual(ds.member.name, dname)
        self.assertEqual(ds.device, wdevice)
        try:
            self.assertEqual(ds.client, None)
        except Exception:
            self.assertEqual(ds.client, None)

        self.assertEqual(ds.group, None)
        self.assertEqual(ds.member.memberType, atype)
        self.assertEqual(ds.member.encoding, encoding)

    # getData test
    # \brief It tests default settings
    def test_getData_client_default(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        el = TangoSource()
        el.device = 'stestp09/testss/s1r228'
        el.memberType = 'attribute'
        el.member.name = 'ScalarString'
        el.client = 'stestp09/testss/s1r228/scalarstring'
        self.assertTrue(isinstance(el, object))
        dt = el.getData()
        self.checkData(dt, "SCALAR", "Hello!", "DevString", [1, 0], None, None)

        el = TangoSource()
        el.group = 'bleble'
        el.device = 'stestp09/testss/s1r228'
        el.memberType = 'attribute'
        el.client = 'stestp09/testss/s1r228/scalarstring'
        el.member.name = 'ScalarString'
        self.assertTrue(isinstance(el, object))
        self.myAssertRaise(DataSourceSetupError, el.getData)

    # getData test
    # \brief It tests default settings
    def test_getData_default(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        el = TangoSource()
        self.assertTrue(isinstance(el, object))
        self.assertEqual(el.getData(), None)

        el = TangoSource()
        el.device = 'stestp09/testss/s1r228'
        self.assertTrue(isinstance(el, object))
        self.assertEqual(el.getData(), None)

        el = TangoSource()
        el.device = 'stestp09/testss/s1r228'
        el.memberType = 'attribute'
        el.member.name = 'ScalarString'
        self.assertTrue(isinstance(el, object))
        dt = el.getData()
        self.checkData(dt, "SCALAR", "Hello!", "DevString", [1, 0], None, None)

        el = TangoSource()
        el.group = 'bleble'
        el.device = 'stestp09/testss/s1r228'
        el.memberType = 'attribute'
        el.member.name = 'ScalarString'
        self.assertTrue(isinstance(el, object))
        self.myAssertRaise(DataSourceSetupError, el.getData)

    # getData test
    # \brief It tests default settings
    def test_setDataSources_default(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        el = TangoSource()
        self.assertTrue(isinstance(el, object))
        pl = pool()
        self.assertTrue('TANGO' not in pl.common.keys())

        self.assertEqual(el.setDataSources(pl), None)
        self.assertTrue('TANGO' in pl.common.keys())
        self.assertEqual(pl.common['TANGO'], {})

        el = TangoSource()
        el.device = 'stestp09/testss/s1r228'
        self.assertTrue(isinstance(el, object))
        self.assertTrue('TANGO' in pl.common.keys())
        self.assertEqual(el.setDataSources(pl), None)
        self.assertTrue('TANGO' in pl.common.keys())
        self.assertEqual(pl.common['TANGO'], {})

        el = TangoSource()
        el.group = 'bleble'
        el.device = 'stestp09/testss/s1r228'
        el.memberType = 'attribute'
        el.member.name = 'ScalarString'
        self.assertTrue(isinstance(el, object))
        self.assertTrue('TANGO' in pl.common.keys())
        self.assertEqual(el.setDataSources(pl), None)
        self.assertTrue('TANGO' in pl.common.keys())
        cm = pl.common['TANGO']
        self.assertEqual(len(cm), 1)
        gr = cm['bleble']
        self.assertTrue(isinstance(gr, TgGroup))
# TODO proxy [setup] and ..

        el = TangoSource()
        el.group = 'bleble2'
        el.device = 'stestp09/testss/s2r228'
        el.memberType = 'attribute'
        el.member.name = 'ScalarString'
        self.assertTrue(isinstance(el, object))
        self.assertTrue('TANGO' in pl.common.keys())
        self.assertEqual(el.setDataSources(pl), None)
        self.assertTrue('TANGO' in pl.common.keys())
        cm = pl.common['TANGO']
        self.assertEqual(len(cm), 2)
        self.assertTrue(isinstance(cm['bleble'], TgGroup))
        self.assertTrue(isinstance(cm['bleble2'], TgGroup))

        gr = cm['bleble2']

        self.assertEqual(type(gr.lock), thread.LockType)
        self.assertEqual(gr.counter, 0)
        self.assertEqual(len(gr.devices), 1)
        dv = gr.devices[el.device]
        self.assertTrue(isinstance(dv, TgDevice))
        self.assertEqual(dv.device, el.device)
        self.assertEqual(dv.device, el.device)
        self.assertEqual(dv.proxy, None)
        self.assertEqual(dv.attributes, [el.member.name])
        self.assertEqual(dv.commands, [])
        self.assertEqual(dv.properties, [])

        mbs = dv.members
        self.assertEqual(len(mbs), 1)
        self.assertTrue(isinstance(mbs[el.member.name], TgMember))
        self.assertEqual(mbs[el.member.name].name, el.member.name)
        self.assertEqual(mbs[el.member.name].memberType, el.member.memberType)
        self.assertEqual(mbs[el.member.name].encoding, el.member.encoding)

    # getData test
    # \brief It tests default settings
    def test_getData_scalar(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr1 = {
            "ScalarBoolean": ["bool", "DevBoolean", True],
            "ScalarUChar": ["uint8", "DevUChar", 23],
            "ScalarShort": ["int16", "DevShort", -123],
            "ScalarUShort": ["uint16", "DevUShort", 1234],
            "ScalarLong": ["int64", "DevLong", -124],
            "ScalarULong": ["uint64", "DevULong", 234],
            "ScalarLong64": ["int64", "DevLong64", 234],
            "ScalarULong64": ["uint64", "DevULong64", 23],
            "ScalarFloat": ["float32", "DevFloat", 12.234, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.456673e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTrue"],
        }

        arr2 = {
            "State": ["string", "DevState", tango._tango.DevState.ON],
        }

        arr3 = {
            "ScalarEncoded": [
                "string", "DevEncoded",
                ("UTF8", b"Hello UTF8! Pr\xc3\xb3ba \xe6\xb5\x8b")],
            "SpectrumEncoded": [
                "string", "DevEncoded",
                ('INT32',
                 b'\xd2\x04\x00\x00.\x16\x00\x00-\x00\x00\x00Y\x01\x00\x00')],
        }

        for k in arr1:
            self._simps.dp.write_attribute(k, arr1[k][2])

        arr = dict(arr1, **(arr2))

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][2], arr[k][1], [1, 0], None, None,
                arr[k][3] if len(arr[k]) > 3
                else 0)

        if not PYTG_BUG_213:
            for k in arr3:
                el = TangoSource()
                el.device = 'stestp09/testss/s1r228'
                el.member.memberType = 'attribute'
                el.member.name = k
                el.member.encoding = arr3[k][2][0]
                dp = DecoderPool()
                dt = el.setDecoders(dp)
                dt = el.getData()
                self.checkData(dt, "SCALAR", arr3[k][2], arr3[k][1], [1, 0],
                               arr3[k][2][0], dp)

    # getData test
    # \brief It tests default settings
    def test_getData_client_scalar(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr1 = {
            "ScalarBoolean": ["bool", "DevBoolean", True, "DevBoolean", False],
            "ScalarUChar": ["uint8", "DevUChar", 23, "DevLong64", 443],
            "ScalarShort": ["int16", "DevShort", -123, "DevLong64", 234],
            "ScalarUShort": ["uint16", "DevUShort", 1234, "DevLong64", 23],
            "ScalarLong": ["int64", "DevLong", -124, "DevLong64", -23],
            "ScalarULong": ["uint64", "DevULong", 234, "DevLong64", 23],
            "ScalarLong64": ["int64", "DevLong64", 234, "DevLong64", -13],
            "ScalarULong64": ["uint64", "DevULong64", 23, "DevLong64", 223],
            "ScalarFloat": ["float32", "DevFloat", 12.234, "DevDouble",
                            -12.234, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.456673e+02,
                             "DevDouble", +2.456673e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTrue", "DevString",
                             "MyFaTrue"],
        }

        arr2 = {
            "State": ["string", "DevState", tango._tango.DevState.ON,
                      "DevState", tango._tango.DevState.ON],
        }

        arr3 = {
            "ScalarEncoded": [
                "string", "DevEncoded", (
                    "UTF8", b"Hello UTF8! Pr\xc3\xb3ba \xe6\xb5\x8b")],
            "SpectrumEncoded": [
                "string", "DevEncoded",
                ('INT32',
                 b'\xd2\x04\x00\x00.\x16\x00\x00-\x00\x00\x00Y\x01\x00\x00')],
        }

        for k in arr1:
            self._simps.dp.write_attribute(k, arr1[k][2])

        arr = dict(arr1, **(arr2))

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][2], arr[k][1], [1, 0], None, None,
                arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                gjson = '{"data":{"%s":"%s"}}' % (sclient, arr[k][4])
            elif k == "ScalarBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][4]).lower())
            else:
                gjson = '{"data":{"%s":%s}}' % (sclient, arr[k][4])
            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()
            self.checkData(dt, "SCALAR", arr[k][4],
                           arr[k][3], [], None, None,
                           arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "ScalarString":
                ljson = '{"data":{"%s":"%s"}}' % (sclient, arr[k][4])
            elif k == "ScalarBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][4]).lower())
            else:
                ljson = '{"data":{"%s":%s}}' % (sclient, arr[k][4])
            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(dt, "SCALAR", arr[k][4],
                           arr[k][3], [], None, None,
                           arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "ScalarString":
                ljson = '{"data":{"%s":"%s"}}' % (sclient, arr[k][4])
            elif k == "ScalarBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][4]).lower())
            else:
                ljson = '{"data":{"%s":%s}}' % (sclient, arr[k][4])
            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(dt, "SCALAR", arr[k][4],
                           arr[k][3], [], None, None,
                           arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "ScalarString":
                gjson = '{"data":{"%s":"%s"}}' % (sclient, arr[k][2])
                ljson = '{"data":{"%s":"%s"}}' % (sclient, arr[k][4])
            elif k == "ScalarBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][2]).lower())
                ljson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][4]).lower())
            else:
                gjson = '{"data":{"%s":%s}}' % (sclient, arr[k][2])
                ljson = '{"data":{"%s":%s}}' % (sclient, arr[k][4])
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(dt, "SCALAR", arr[k][4],
                           arr[k][3], [], None, None,
                           arr[k][5] if len(arr[k]) > 5 else 0)

        if not PYTG_BUG_213:
            for k in arr3:
                el = TangoSource()
                el.device = 'stestp09/testss/s1r228'
                el.member.memberType = 'attribute'
                el.member.name = k
                el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
                sclient = 'stestp09/testss/s1r228/'
                el.member.encoding = arr3[k][2][0]
                dp = DecoderPool()
                dt = el.setDecoders(dp)
                dt = el.getData()
                self.checkData(dt, "SCALAR", arr3[k][
                               2], arr3[k][1], [1, 0], arr3[k][2][0], dp)

    # getData test
    # \brief It tests default settings
    def test_getData_client_scalar_sar(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr1 = {
            "ScalarBoolean": ["bool", "DevBoolean", True, "DevBoolean", False],
            "ScalarUChar": ["uint8", "DevUChar", 23, "DevLong64", 443],
            "ScalarShort": ["int16", "DevShort", -123, "DevLong64", 234],
            "ScalarUShort": ["uint16", "DevUShort", 1234, "DevLong64", 23],
            "ScalarLong": ["int64", "DevLong", -124, "DevLong64", -23],
            "ScalarULong": ["uint64", "DevULong", 234, "DevLong64", 23],
            "ScalarLong64": ["int64", "DevLong64", 234, "DevLong64", -13],
            "ScalarULong64": ["uint64", "DevULong64", 23, "DevLong64", 223],
            "ScalarFloat": ["float32", "DevFloat", 12.234, "DevDouble",
                            -12.234, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.456673e+02,
                             "DevDouble", +2.456673e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTrue", "DevString",
                             "MyFaTrue"],
        }

        arr2 = {
            "State": ["string", "DevState", tango._tango.DevState.ON,
                      "DevState", tango._tango.DevState.ON],
        }

        arr3 = {
            "ScalarEncoded": [
                "string", "DevEncoded",
                ("UTF8", b"Hello UTF8! Pr\xc3\xb3ba \xe6\xb5\x8b")],
            "SpectrumEncoded": [
                "string", "DevEncoded",
                ('INT32',
                 b'\xd2\x04\x00\x00.\x16\x00\x00-\x00\x00\x00Y\x01\x00\x00')],
        }

        for k in arr1:
            self._simps.dp.write_attribute(k, arr1[k][2])

        arr = dict(arr1, **(arr2))

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][2], arr[k][1], [1, 0], None, None,
                arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                gjson = '{"data":{"%s":"%s"}}' % (el.client, arr[k][4])
            elif k == "ScalarBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][4]).lower())
            else:
                gjson = '{"data":{"%s":%s}}' % (el.client, arr[k][4])
            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][4],
                arr[k][3], [], None, None, arr[k][5]
                if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                ljson = '{"data":{"%s":"%s"}}' % (el.client, arr[k][4])
            elif k == "ScalarBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][4]).lower())
            else:
                ljson = '{"data":{"%s":%s}}' % (el.client, arr[k][4])
            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][4],
                arr[k][3], [], None, None, arr[k][5]
                if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                ljson = '{"data":{"%s":"%s"}}' % (el.client, arr[k][4])
            elif k == "ScalarBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][4]).lower())
            else:
                ljson = '{"data":{"%s":%s}}' % (el.client, arr[k][4])
            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][4],
                arr[k][3], [], None, None, arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                gjson = '{"data":{"%s":"%s"}}' % (el.client, arr[k][2])
                ljson = '{"data":{"%s":"%s"}}' % (el.client, arr[k][4])
            elif k == "ScalarBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][2]).lower())
                ljson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][4]).lower())
            else:
                gjson = '{"data":{"%s":%s}}' % (el.client, arr[k][2])
                ljson = '{"data":{"%s":%s}}' % (el.client, arr[k][4])
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][4],
                arr[k][3], [], None, None, arr[k][5] if len(arr[k]) > 5 else 0)

        if not PYTG_BUG_213:
            for k in arr3:
                el = TangoSource()
                el.device = 'stestp09/testss/s1r228'
                el.member.memberType = 'attribute'
                el.member.name = k
                el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
                el.member.encoding = arr3[k][2][0]
                dp = DecoderPool()
                dt = el.setDecoders(dp)
                dt = el.getData()
                self.checkData(dt, "SCALAR", arr3[k][
                               2], arr3[k][1], [1, 0], arr3[k][2][0], dp)

    # getData test
    # \brief It tests default settings
    def test_getData_client_scalar_tango(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr1 = {
            "ScalarBoolean": ["bool", "DevBoolean", True, "DevBoolean", False],
            "ScalarUChar": ["uint8", "DevUChar", 23, "DevLong64", 443],
            "ScalarShort": ["int16", "DevShort", -123, "DevLong64", 234],
            "ScalarUShort": ["uint16", "DevUShort", 1234, "DevLong64", 23],
            "ScalarLong": ["int64", "DevLong", -124, "DevLong64", -23],
            "ScalarULong": ["uint64", "DevULong", 234, "DevLong64", 23],
            "ScalarLong64": ["int64", "DevLong64", 234, "DevLong64", -13],
            "ScalarULong64": ["uint64", "DevULong64", 23, "DevLong64", 223],
            "ScalarFloat": ["float32", "DevFloat", 12.234, "DevDouble",
                            -12.234, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.456673e+02,
                             "DevDouble", +2.456673e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTrue", "DevString",
                             "MyFaTrue"],
        }

        arr2 = {
            "State": ["string", "DevState", tango._tango.DevState.ON,
                      "DevState", tango._tango.DevState.ON],
        }

        arr3 = {
            "ScalarEncoded": [
                "string", "DevEncoded",
                ("UTF8", b"Hello UTF8! Pr\xc3\xb3ba \xe6\xb5\x8b")],
            "SpectrumEncoded": [
                "string", "DevEncoded",
                ('INT32',
                 b'\xd2\x04\x00\x00.\x16\x00\x00-\x00\x00\x00Y\x01\x00\x00')],
        }

        for k in arr1:
            self._simps.dp.write_attribute(k, arr1[k][2])

        arr = dict(arr1, **(arr2))

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][2], arr[k][1], [1, 0], None, None,
                arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                gjson = '{"data":{"tango://%s":"%s"}}' % (el.client, arr[k][4])
            elif k == "ScalarBoolean":
                gjson = '{"data":{"tango://%s":%s}}' % (
                    el.client, str(arr[k][4]).lower())
            else:
                gjson = '{"data":{"tango://%s":%s}}' % (el.client, arr[k][4])
            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][4],
                arr[k][3], [], None, None, arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                ljson = '{"data":{"tango://%s":"%s"}}' % (el.client, arr[k][4])
            elif k == "ScalarBoolean":
                ljson = '{"data":{"tango://%s":%s}}' % (
                    el.client, str(arr[k][4]).lower())
            else:
                ljson = '{"data":{"tango://%s":%s}}' % (el.client, arr[k][4])
            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][4],
                arr[k][3], [], None, None, arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                ljson = '{"data":{"tango://%s":"%s"}}' % (el.client, arr[k][4])
            elif k == "ScalarBoolean":
                ljson = '{"data":{"tango://%s":%s}}' % (
                    el.client, str(arr[k][4]).lower())
            else:
                ljson = '{"data":{"tango://%s":%s}}' % (el.client, arr[k][4])
            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][4],
                arr[k][3], [], None, None, arr[k][5] if len(arr[k]) > 5 else 0)

        for k in arr1:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            if k == "ScalarString":
                gjson = '{"data":{"tango://%s":"%s"}}' % (el.client, arr[k][2])
                ljson = '{"data":{"tango://%s":"%s"}}' % (el.client, arr[k][4])
            elif k == "ScalarBoolean":
                gjson = '{"data":{"tango://%s":%s}}' % (
                    el.client, str(arr[k][2]).lower())
                ljson = '{"data":{"tango://%s":%s}}' % (
                    el.client, str(arr[k][4]).lower())
            else:
                gjson = '{"data":{"tango://%s":%s}}' % (el.client, arr[k][2])
                ljson = '{"data":{"tango://%s":%s}}' % (el.client, arr[k][4])
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][4],
                arr[k][3], [], None, None, arr[k][5] if len(arr[k]) > 5 else 0)

        if not PYTG_BUG_213:
            for k in arr3:
                el = TangoSource()
                el.device = 'stestp09/testss/s1r228'
                el.member.memberType = 'attribute'
                el.member.name = k
                el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
                el.member.encoding = arr3[k][2][0]
                dp = DecoderPool()
                dt = el.setDecoders(dp)
                dt = el.getData()
                self.checkData(dt, "SCALAR", arr3[k][
                               2], arr3[k][1], [1, 0], arr3[k][2][0], dp)

    # getData test
    # \brief It tests default settings
    def test_getData_scalar_tl(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr1 = {
            "ScalarBoolean": ["bool", "DevBoolean", True],
            "ScalarUChar": ["uint8", "DevUChar", 23],
            "ScalarShort": ["int16", "DevShort", -123],
            "ScalarUShort": ["uint16", "DevUShort", 1234],
            "ScalarLong": ["int64", "DevLong", -124],
            "ScalarULong": ["uint64", "DevULong", 234],
            "ScalarLong64": ["int64", "DevLong64", 234],
            "ScalarULong64": ["uint64", "DevULong64", 23],
            "ScalarFloat": ["float32", "DevFloat", 12.234, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.456673e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTrue"],
        }

        arr2 = {
            "State": ["string", "DevState", tango._tango.DevState.ON],
        }

        arr3 = {
            "ScalarEncoded": [
                "string", "DevEncoded",
                ("UTF8", b"Hello UTF8! Pr\xc3\xb3ba \xe6\xb5\x8b")],
            "SpectrumEncoded": [
                "string", "DevEncoded",
                ('INT32',
                 b'\xd2\x04\x00\x00.\x16\x00\x00-\x00\x00\x00Y\x01\x00\x00')],
        }

        for k in arr1:
            self._simps.dp.write_attribute(k, arr1[k][2])

        arr = dict(arr1, **(arr2))

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k.lower()
            dt = el.getData()
            self.checkData(
                dt, "SCALAR", arr[k][2], arr[k][1], [1, 0], None, None,
                arr[k][3] if len(arr[k]) > 3 else 0)

        if not PYTG_BUG_213:
            for k in arr3:
                el = TangoSource()
                el.device = 'stestp09/testss/s1r228'
                el.member.memberType = 'attribute'
                el.member.name = k.lower()
                el.member.encoding = arr3[k][2][0]
                dp = DecoderPool()
                dt = el.setDecoders(dp)
                dt = el.getData()
                self.checkData(dt, "SCALAR", arr3[k][
                               2], arr3[k][1], [1, 0], arr3[k][2][0], dp)

    # getData test
    # \brief It tests default settings
    def test_getData_scalar_group(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr1 = {
            "ScalarBoolean": ["bool", "DevBoolean", True],
            "ScalarUChar": ["uint8", "DevUChar", 23],
            "ScalarShort": ["int16", "DevShort", -123],
            "ScalarUShort": ["uint16", "DevUShort", 1234],
            "ScalarLong": ["int64", "DevLong", -124],
            "ScalarULong": ["uint64", "DevULong", 234],
            "ScalarLong64": ["int64", "DevLong64", 234],
            "ScalarULong64": ["uint64", "DevULong64", 23],
            "ScalarFloat": ["float32", "DevFloat", 12.234, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.456673e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTrue"],
        }

        arr1b = {
            "ScalarBoolean": ["bool", "DevBoolean", False],
            "ScalarUChar": ["uint8", "DevUChar", 13],
            "ScalarShort": ["int16", "DevShort", -233],
            "ScalarUShort": ["uint16", "DevUShort", 3114],
            "ScalarLong": ["int64", "DevLong", -144],
            "ScalarULong": ["uint64", "DevULong", 134],
            "ScalarLong64": ["int64", "DevLong64", 214],
            "ScalarULong64": ["uint64", "DevULong64", 14],
            "ScalarFloat": ["float32", "DevFloat", 11.133, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.111173e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTsdf"],
        }

        arr2 = {
            "State": ["string", "DevState", tango._tango.DevState.ON],
        }

        arr3 = {
            "ScalarEncoded": [
                "string", "DevEncoded",
                ("UTF8", b"Hello UTF8! Pr\xc3\xb3ba \xe6\xb5\x8b")],
            "SpectrumEncoded": [
                "string", "DevEncoded",
                ('INT32',
                 b'\xd2\x04\x00\x00.\x16\x00\x00-\x00\x00\x00Y\x01\x00\x00')],
        }

        # counter = self.__rnd.randint(-2, 10)

        for k in arr1:
            self._simps.dp.write_attribute(k, arr1[k][2])
        for k in arr1b:
            self._simps2.dp.write_attribute(k, arr1b[k][2])

        arr = dict(arr1, **(arr2))
        arrb = dict(arr1b, **(arr2))

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'attribute'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'attribute'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)

        dt = el[k].getData()
        dt = el2[k].getData()
        for k in arr1b:
            self._simps.dp.write_attribute(k, arr1b[k][2])
        for k in arr1:
            self._simps2.dp.write_attribute(k, arr1[k][2])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arr[k][2], arr[k][1],
                           [1, 0], None, None,
                           arr[k][3] if len(arr[k]) > 3 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(
                dt, "SCALAR", arrb[k][2], arrb[k][1], [1, 0], None, None,
                arrb[k][3] if len(arrb[k]) > 3 else 0)

        pl.counter = 2

        for k in arr:
            dt = el[k].getData()
            self.checkData(
                dt, "SCALAR", arrb[k][2], arrb[k][1], [1, 0], None, None,
                arrb[k][3] if len(arrb[k]) > 3 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(
                dt, "SCALAR", arr[k][2], arr[k][1], [1, 0], None, None,
                arr[k][3] if len(arr[k]) > 3 else 0)

        if not PYTG_BUG_213:
            for k in arr3:
                print(k)
                el = TangoSource()
                el.device = 'stestp09/testss/s1r228'
                el.member.memberType = 'attribute'
                el.member.name = k
                el.member.encoding = arr3[k][2][0]
                dp = DecoderPool()
                dt = el.setDecoders(dp)
                dt = el.getData()
                self.checkData(
                    dt, "SCALAR", arr3[k][2], arr3[k][1], [1, 0],
                    arr3[k][2][0],
                    dp)

    # getData test
    # \brief It tests default settings
    def test_getData_scalar_group_tl(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr1 = {
            "ScalarBoolean": ["bool", "DevBoolean", True],
            "ScalarUChar": ["uint8", "DevUChar", 23],
            "ScalarShort": ["int16", "DevShort", -123],
            "ScalarUShort": ["uint16", "DevUShort", 1234],
            "ScalarLong": ["int64", "DevLong", -124],
            "ScalarULong": ["uint64", "DevULong", 234],
            "ScalarLong64": ["int64", "DevLong64", 234],
            "ScalarULong64": ["uint64", "DevULong64", 23],
            "ScalarFloat": ["float32", "DevFloat", 12.234, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.456673e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTrue"],
        }

        arr1b = {
            "ScalarBoolean": ["bool", "DevBoolean", False],
            "ScalarUChar": ["uint8", "DevUChar", 13],
            "ScalarShort": ["int16", "DevShort", -233],
            "ScalarUShort": ["uint16", "DevUShort", 3114],
            "ScalarLong": ["int64", "DevLong", -144],
            "ScalarULong": ["uint64", "DevULong", 134],
            "ScalarLong64": ["int64", "DevLong64", 214],
            "ScalarULong64": ["uint64", "DevULong64", 14],
            "ScalarFloat": ["float32", "DevFloat", 11.133, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.111173e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTsdf"],
        }

        arr2 = {
            "State": ["string", "DevState", tango._tango.DevState.ON],
        }

        arr3 = {
            "ScalarEncoded": [
                "string", "DevEncoded",
                ("UTF8", b"Hello UTF8! Pr\xc3\xb3ba \xe6\xb5\x8b")],
            "SpectrumEncoded": [
                "string", "DevEncoded",
                ('INT32',
                 b'\xd2\x04\x00\x00.\x16\x00\x00-\x00\x00\x00Y\x01\x00\x00')],
        }

        # counter = self.__rnd.randint(-2, 10)

        for k in arr1:
            self._simps.dp.write_attribute(k, arr1[k][2])
        for k in arr1b:
            self._simps2.dp.write_attribute(k, arr1b[k][2])

        arr = dict(arr1, **(arr2))
        arrb = dict(arr1b, **(arr2))

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'attribute'
            el[k].member.name = k.lower()
            self.assertEqual(el[k].setDataSources(pl), None)

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'attribute'
            el2[k].member.name = k.lower()
            self.assertEqual(el2[k].setDataSources(pl), None)

        dt = el[k].getData()
        dt = el2[k].getData()
        for k in arr1b:
            self._simps.dp.write_attribute(k, arr1b[k][2])
        for k in arr1:
            self._simps2.dp.write_attribute(k, arr1[k][2])

        for k in arr:
            dt = el[k].getData()
            self.checkData(
                dt, "SCALAR", arr[k][2], arr[k][1], [
                    1, 0], None, None, arr[k][3] if len(arr[k]) > 3 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(
                dt, "SCALAR", arrb[k][2], arrb[k][1], [
                    1, 0], None, None, arrb[k][3] if len(arrb[k]) > 3 else 0)

        pl.counter = 2

        for k in arr:
            dt = el[k].getData()
            self.checkData(
                dt, "SCALAR", arrb[k][2], arrb[k][1], [
                    1, 0], None, None, arrb[k][3] if len(arrb[k]) > 3 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(
                dt, "SCALAR", arr[k][2], arr[k][1], [1, 0],
                None, None, arr[k][3] if len(arr[k]) > 3 else 0)

        if not PYTG_BUG_213:
            for k in arr3:
                el = TangoSource()
                el.device = 'stestp09/testss/s1r228'
                el.member.memberType = 'attribute'
                el.member.name = k
                el.member.encoding = arr3[k][2][0]
                dp = DecoderPool()
                dt = el.setDecoders(dp)
                dt = el.getData()
                self.checkData(dt, "SCALAR", arr3[k][
                               2], arr3[k][1], [1, 0], arr3[k][2][0], dp)

    # getData test
    # \brief It tests default settings
    def test_getData_scalar_group_noorder(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr1 = {
            "ScalarBoolean": ["bool", "DevBoolean", True],
            "ScalarUChar": ["uint8", "DevUChar", 23],
            "ScalarShort": ["int16", "DevShort", -123],
            "ScalarUShort": ["uint16", "DevUShort", 1234],
            "ScalarLong": ["int64", "DevLong", -124],
            "ScalarULong": ["uint64", "DevULong", 234],
            "ScalarLong64": ["int64", "DevLong64", 234],
            "ScalarULong64": ["uint64", "DevULong64", 23],
            "ScalarFloat": ["float32", "DevFloat", 12.234, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.456673e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTrue"],
        }

        arr1b = {
            "ScalarBoolean": ["bool", "DevBoolean", False],
            "ScalarUChar": ["uint8", "DevUChar", 13],
            "ScalarShort": ["int16", "DevShort", -233],
            "ScalarUShort": ["uint16", "DevUShort", 3114],
            "ScalarLong": ["int64", "DevLong", -144],
            "ScalarULong": ["uint64", "DevULong", 134],
            "ScalarLong64": ["int64", "DevLong64", 214],
            "ScalarULong64": ["uint64", "DevULong64", 14],
            "ScalarFloat": ["float32", "DevFloat", 11.133, 1e-5],
            "ScalarDouble": ["float64", "DevDouble", -2.111173e+02, 1e-14],
            "ScalarString": ["string", "DevString", "MyTsdf"],
        }

        arr2 = {
            "State": ["string", "DevState", tango._tango.DevState.ON],
        }

        arr3 = {
            "ScalarEncoded": [
                "string", "DevEncoded",
                ("UTF8", b"Hello UTF8! Pr\xc3\xb3ba \xe6\xb5\x8b")],
            "SpectrumEncoded": [
                "string", "DevEncoded",
                ('INT32',
                 b'\xd2\x04\x00\x00.\x16\x00\x00-\x00\x00\x00Y\x01\x00\x00')],
        }

        # counter = self.__rnd.randint(-2, 10)

        for k in arr1:
            self._simps.dp.write_attribute(k, arr1[k][2])
        for k in arr1b:
            self._simps2.dp.write_attribute(k, arr1b[k][2])

        arr = dict(arr1, **(arr2))
        arrb = dict(arr1b, **(arr2))

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'attribute'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)
            dt = el[k].getData()

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'attribute'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)
            dt = el2[k].getData()

        dt = el[k].getData()
        dt = el2[k].getData()
        for k in arr1b:
            self._simps.dp.write_attribute(k, arr1b[k][2])
        for k in arr1:
            self._simps2.dp.write_attribute(k, arr1[k][2])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arr[k][2], arr[k][1], [
                           1, 0], None, None, arr[k][3]
                           if len(arr[k]) > 3 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", arrb[k][2], arrb[k][1], [
                           1, 0], None, None, arrb[k][3]
                           if len(arrb[k]) > 3 else 0)

        pl.counter = 2

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arrb[k][2], arrb[k][1], [
                           1, 0], None, None, arrb[k][3]
                           if len(arrb[k]) > 3 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", arr[k][2], arr[k][1], [
                           1, 0], None, None, arr[k][3]
                           if len(arr[k]) > 3 else 0)

        if not PYTG_BUG_213:
            for k in arr3:
                el = TangoSource()
                el.device = 'stestp09/testss/s1r228'
                el.member.memberType = 'attribute'
                el.member.name = k
                el.member.encoding = arr3[k][2][0]
                dp = DecoderPool()
                dt = el.setDecoders(dp)
                dt = el.getData()
                self.checkData(dt, "SCALAR", arr3[k][
                               2], arr3[k][1], [1, 0], arr3[k][2][0], dp)

    # getData test
    # \brief It tests default settings
    def test_getData_spectrum(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "SpectrumBoolean": ["bool", "DevBoolean", True, [1, 0]],
            "SpectrumUChar": ["uint8", "DevUChar", 23, [1, 0]],
            "SpectrumShort": ["int16", "DevShort", -123, [1, 0]],
            "SpectrumUShort": ["uint16", "DevUShort", 1234, [1, 0]],
            "SpectrumLong": ["int64", "DevLong", -124, [1, 0]],
            "SpectrumULong": ["uint64", "DevULong", 234, [1, 0]],
            "SpectrumLong64": ["int64", "DevLong64", 234, [1, 0]],
            "SpectrumULong64": ["uint64", "DevULong64", 23, [1, 0]],
            "SpectrumFloat": ["float32", "DevFloat", 12.234, [1, 0], 1e-5],
            "SpectrumDouble": ["float64", "DevDouble", -2.456673e+02,
                               [1, 0], 1e-14],
            "SpectrumString": ["string", "DevString", "MyTrue", [1, 0]],
        }

        for k in arr:

            if arr[k][1] != "DevBoolean":
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(0, 3)]
                arr[k][2] = [arr[k][2] * self.__rnd.randint(0, 3)
                             for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10)]
                arr[k][2] = [(True if self.__rnd.randint(0, 1) else False)
                             for c in range(mlen[0])]

            arr[k][3] = [mlen[0], 0]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            dt = el.getData()
            self.checkData(dt, "SPECTRUM", arr[k][2], arr[k][1], arr[
                           k][3], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_client_spectrum(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "SpectrumBoolean": ["bool", "DevBoolean", True, [1, 0],
                                "DevBoolean", False],
            "SpectrumUChar": ["uint8", "DevUChar", 23, [1, 0],
                              "DevLong64", 2],
            "SpectrumShort": ["int16", "DevShort", -123, [1, 0],
                              "DevLong64", -13],
            "SpectrumUShort": ["uint16", "DevUShort", 1234, [1, 0],
                               "DevLong64", 134],
            "SpectrumLong": ["int64", "DevLong", -124, [1, 0],
                             "DevLong64", -1213],
            "SpectrumULong": ["uint64", "DevULong", 234, [1, 0],
                              "DevLong64", 23],
            "SpectrumLong64": ["int64", "DevLong64", 234, [1, 0],
                               "DevLong64", 24],
            "SpectrumULong64": ["uint64", "DevULong64", 23, [1, 0],
                                "DevLong64", 2],
            "SpectrumFloat": ["float32", "DevFloat", 12.23, [1, 0],
                              "DevDouble", 1.234, 1e-5],
            "SpectrumDouble": ["float64", "DevDouble", -2.456673e+02,
                               [1, 0], "DevDouble", -2.4563e+02, 1e-14],
            "SpectrumString": ["string", "DevString", "MyTrue", [1, 0],
                               "DevString", "MyTsfdrue"],
        }

        for k in arr:
            if arr[k][1] != "DevBoolean":
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(0, 3)]
                arr[k][2] = [arr[k][2] * self.__rnd.randint(0, 3)
                             for c in range(mlen[0])]
                arr[k][5] = [arr[k][5] * self.__rnd.randint(0, 3)
                             for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10)]
                arr[k][2] = [(True if self.__rnd.randint(0, 1) else False)
                             for c in range(mlen[0])]
                arr[k][5] = [("true" if self.__rnd.randint(0, 1) else "false")
                             for c in range(mlen[0])]

            arr[k][3] = [mlen[0], 0]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            dt = el.getData()
            self.checkData(dt, "SPECTRUM", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "SpectrumString":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][5]).replace("'", "\""))
            elif k == "SpectrumBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + ''.join([a + ',' for a in arr[k][5]])[:-1] + "]")
            else:
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + ''.join([str(a) + ','
                                   for a in arr[k][5]])[:-1] + "]")

            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()
            if arr[k][1] == "DevBoolean":
                self.checkData(
                    dt, "SPECTRUM", [Converters.toBool(a) for a in arr[k][5]],
                    arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(
                    dt, "SPECTRUM", arr[k][5], arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "SpectrumString":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][5]).replace("'", "\""))
            elif k == "SpectrumBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + ''.join([a + ',' for a in arr[k][5]])[:-1] + "]")
            else:
                ljson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + ''.join([str(a) + ','
                                   for a in arr[k][5]])[:-1] + "]")

            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            if arr[k][1] == "DevBoolean":
                self.checkData(
                    dt, "SPECTRUM", [Converters.toBool(a) for a in arr[k][5]],
                    arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(
                    dt, "SPECTRUM", arr[k][5], arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "SpectrumString":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][2]).replace("'", "\""))
                ljson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][5]).replace("'", "\""))
            elif k == "SpectrumBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + ''.join([a + ',' for a in arr[k][5]])[:-1] + "]")
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + ''.join([str(a).lower() + ','
                                   for a in arr[k][2]])[:-1] + "]")
            else:
                ljson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + ''.join([str(a) + ','
                                   for a in arr[k][5]])[:-1] + "]")
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + ''.join([str(a) + ','
                                   for a in arr[k][2]])[:-1] + "]")

            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            if arr[k][1] == "DevBoolean":
                self.checkData(
                    dt, "SPECTRUM", [Converters.toBool(a) for a in arr[k][5]],
                    arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(
                    dt, "SPECTRUM", arr[k][5], arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_client_spectrum_sar(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "SpectrumBoolean": ["bool", "DevBoolean", True, [1, 0],
                                "DevBoolean", False],
            "SpectrumUChar": ["uint8", "DevUChar", 23, [1, 0],
                              "DevLong64", 2],
            "SpectrumShort": ["int16", "DevShort", -123, [1, 0],
                              "DevLong64", -13],
            "SpectrumUShort": ["uint16", "DevUShort", 1234, [1, 0],
                               "DevLong64", 134],
            "SpectrumLong": ["int64", "DevLong", -124, [1, 0],
                             "DevLong64", -1213],
            "SpectrumULong": ["uint64", "DevULong", 234, [1, 0],
                              "DevLong64", 23],
            "SpectrumLong64": ["int64", "DevLong64", 234, [1, 0],
                               "DevLong64", 24],
            "SpectrumULong64": ["uint64", "DevULong64", 23, [1, 0],
                                "DevLong64", 2],
            "SpectrumFloat": ["float32", "DevFloat", 12.23, [1, 0],
                              "DevDouble", 1.234, 1e-5],
            "SpectrumDouble": ["float64", "DevDouble", -2.456673e+02,
                               [1, 0], "DevDouble", -2.4563e+02, 1e-14],
            "SpectrumString": ["string", "DevString", "MyTrue", [1, 0],
                               "DevString", "MyTsfdrue"],
        }

        for k in arr:
            if arr[k][1] != "DevBoolean":
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(0, 3)]
                arr[k][2] = [arr[k][2] * self.__rnd.randint(0, 3)
                             for c in range(mlen[0])]
                arr[k][5] = [arr[k][5] * self.__rnd.randint(0, 3)
                             for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10)]
                arr[k][2] = [(True if self.__rnd.randint(0, 1) else False)
                             for c in range(mlen[0])]
                arr[k][5] = [("true" if self.__rnd.randint(0, 1) else "false")
                             for c in range(mlen[0])]

            arr[k][3] = [mlen[0], 0]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            dt = el.getData()
            self.checkData(dt, "SPECTRUM", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            # sclient = 'stestp09/testss/s1r228'
            if k == "SpectrumString":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][5]).replace("'", "\""))
            elif k == "SpectrumBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + ''.join([a + ',' for a in arr[k][5]])[:-1] + "]")
            else:
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + ''.join([str(a) + ','
                                   for a in arr[k][5]])[:-1] + "]")

            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()
            if arr[k][1] == "DevBoolean":
                self.checkData(
                    dt, "SPECTRUM", [Converters.toBool(a) for a in arr[k][5]],
                    arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(
                    dt, "SPECTRUM", arr[k][5], arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            # sclient = 'stestp09/testss/s1r228'
            if k == "SpectrumString":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][5]).replace("'", "\""))
            elif k == "SpectrumBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + ''.join([a + ',' for a in arr[k][5]])[:-1] + "]")
            else:
                ljson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + ''.join([str(a) + ','
                                   for a in arr[k][5]])[:-1] + "]")

            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            if arr[k][1] == "DevBoolean":
                self.checkData(
                    dt, "SPECTRUM", [Converters.toBool(a) for a in arr[k][5]],
                    arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(
                    dt, "SPECTRUM", arr[k][5], arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            # sclient = 'stestp09/testss/s1r228'
            if k == "SpectrumString":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][2]).replace("'", "\""))
                ljson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][5]).replace("'", "\""))
            elif k == "SpectrumBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + ''.join([a + ',' for a in arr[k][5]])[:-1] + "]")
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + ''.join([str(a).lower() + ','
                                   for a in arr[k][2]])[:-1] + "]")
            else:
                ljson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + ''.join([str(a) + ','
                                   for a in arr[k][5]])[:-1] + "]")
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + ''.join([str(a) + ','
                                   for a in arr[k][2]])[:-1] + "]")

            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()
            if arr[k][1] == "DevBoolean":
                self.checkData(
                    dt, "SPECTRUM", [Converters.toBool(a) for a in arr[k][5]],
                    arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(
                    dt, "SPECTRUM", arr[k][5], arr[k][4], [arr[k][3][0]],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_spectrum_group(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "SpectrumBoolean": ["bool", "DevBoolean", True, [1, 0]],
            "SpectrumUChar": ["uint8", "DevUChar", 23, [1, 0]],
            "SpectrumShort": ["int16", "DevShort", -123, [1, 0]],
            "SpectrumUShort": ["uint16", "DevUShort", 1234, [1, 0]],
            "SpectrumLong": ["int64", "DevLong", -124, [1, 0]],
            "SpectrumULong": ["uint64", "DevULong", 234, [1, 0]],
            "SpectrumLong64": ["int64", "DevLong64", 234, [1, 0]],
            "SpectrumULong64": ["uint64", "DevULong64", 23, [1, 0]],
            "SpectrumFloat": ["float32", "DevFloat", 12.234, [1, 0], 1e-5],
            "SpectrumDouble": ["float64", "DevDouble",
                               -2.456673e+02, [1, 0], 1e-14],
            "SpectrumString": ["string", "DevString", "MyTrue", [1, 0]],
        }

        arrb = {
            "SpectrumBoolean": ["bool", "DevBoolean", False, [1, 0]],
            "SpectrumUChar": ["uint8", "DevUChar", 12, [1, 0]],
            "SpectrumShort": ["int16", "DevShort", -113, [1, 0]],
            "SpectrumUShort": ["uint16", "DevUShort", 1114, [1, 0]],
            "SpectrumLong": ["int64", "DevLong", -114, [1, 0]],
            "SpectrumULong": ["uint64", "DevULong", 211, [1, 0]],
            "SpectrumLong64": ["int64", "DevLong64", 211, [1, 0]],
            "SpectrumULong64": ["uint64", "DevULong64", 13, [1, 0]],
            "SpectrumFloat": ["float32", "DevFloat", 11.114, [1, 0], 1e-5],
            "SpectrumDouble": ["float64", "DevDouble",
                               -1.416673e+02, [1, 0], 1e-14],
            "SpectrumString": ["string", "DevString", "My123e", [1, 0]],
        }

        for k in arr:
            if arr[k][1] != "DevBoolean":
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(0, 3)]
                arr[k][2] = [arr[k][2] * self.__rnd.randint(0, 3)
                             for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10)]
                arr[k][2] = [(True if self.__rnd.randint(0, 1) else False)
                             for c in range(mlen[0])]

            arr[k][3] = [mlen[0], 0]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arrb:
            if arrb[k][1] != "DevBoolean":
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(0, 3)]
                arrb[k][2] = [arrb[k][2] * self.__rnd.randint(0, 3)
                              for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10)]
                arrb[k][2] = [(True if self.__rnd.randint(0, 1) else False)
                              for c in range(mlen[0])]

            arrb[k][3] = [mlen[0], 0]
            self._simps2.dp.write_attribute(k, arrb[k][2])

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'attribute'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'attribute'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)

        dt = el[k].getData()
        dt = el2[k].getData()

        for k in arrb:
            self._simps.dp.write_attribute(k, arrb[k][2])
        for k in arr:
            self._simps2.dp.write_attribute(k, arr[k][2])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SPECTRUM", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SPECTRUM", arrb[k][2], arrb[k][1], arrb[k][3],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "SPECTRUM", arrb[k][2], arrb[k][1], arrb[k][3],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "SPECTRUM", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_spectrum_group_noorder(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "SpectrumBoolean": ["bool", "DevBoolean", True, [1, 0]],
            "SpectrumUChar": ["uint8", "DevUChar", 23, [1, 0]],
            "SpectrumShort": ["int16", "DevShort", -123, [1, 0]],
            "SpectrumUShort": ["uint16", "DevUShort", 1234, [1, 0]],
            "SpectrumLong": ["int64", "DevLong", -124, [1, 0]],
            "SpectrumULong": ["uint64", "DevULong", 234, [1, 0]],
            "SpectrumLong64": ["int64", "DevLong64", 234, [1, 0]],
            "SpectrumULong64": ["uint64", "DevULong64", 23, [1, 0]],
            "SpectrumFloat": ["float32", "DevFloat", 12.234, [1, 0], 1e-5],
            "SpectrumDouble": ["float64", "DevDouble",
                               -2.456673e+02, [1, 0], 1e-14],
            "SpectrumString": ["string", "DevString", "MyTrue", [1, 0]],
        }

        arrb = {
            "SpectrumBoolean": ["bool", "DevBoolean", False, [1, 0]],
            "SpectrumUChar": ["uint8", "DevUChar", 12, [1, 0]],
            "SpectrumShort": ["int16", "DevShort", -113, [1, 0]],
            "SpectrumUShort": ["uint16", "DevUShort", 1114, [1, 0]],
            "SpectrumLong": ["int64", "DevLong", -114, [1, 0]],
            "SpectrumULong": ["uint64", "DevULong", 211, [1, 0]],
            "SpectrumLong64": ["int64", "DevLong64", 211, [1, 0]],
            "SpectrumULong64": ["uint64", "DevULong64", 13, [1, 0]],
            "SpectrumFloat": ["float32", "DevFloat", 11.114, [1, 0], 1e-5],
            "SpectrumDouble": ["float64", "DevDouble",
                               -1.416673e+02, [1, 0], 1e-14],
            "SpectrumString": ["string", "DevString", "My123e", [1, 0]],
        }

        for k in arr:
            if arr[k][1] != "DevBoolean":
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(0, 3)]
                arr[k][2] = [arr[k][2] * self.__rnd.randint(0, 3)
                             for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10)]
                arr[k][2] = [(True if self.__rnd.randint(0, 1) else False)
                             for c in range(mlen[0])]

            arr[k][3] = [mlen[0], 0]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arrb:
            if arrb[k][1] != "DevBoolean":
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(0, 3)]
                arrb[k][2] = [arrb[k][2] * self.__rnd.randint(0, 3)
                              for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10)]
                arrb[k][2] = [(True if self.__rnd.randint(0, 1) else False)
                              for c in range(mlen[0])]

            arrb[k][3] = [mlen[0], 0]
            self._simps2.dp.write_attribute(k, arrb[k][2])

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'attribute'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)
            dt = el[k].getData()

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'attribute'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)
            dt = el2[k].getData()

        dt = el[k].getData()
        dt = el2[k].getData()

        for k in arrb:
            self._simps.dp.write_attribute(k, arrb[k][2])
        for k in arr:
            self._simps2.dp.write_attribute(k, arr[k][2])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SPECTRUM", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SPECTRUM", arrb[k][2], arrb[k][1], arrb[k][3],
                           None, None, arrb[k][4]
                           if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "SPECTRUM", arrb[k][2], arrb[k][1], arrb[k][3],
                           None, None, arrb[k][4]
                           if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "SPECTRUM", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_image(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "ImageBoolean": ["bool", "DevBoolean", True, [1, 0]],
            "ImageUChar": ["uint8", "DevUChar", 23, [1, 0]],
            "ImageShort": ["int16", "DevShort", -123, [1, 0]],
            "ImageUShort": ["uint16", "DevUShort", 1234, [1, 0]],
            "ImageLong": ["int64", "DevLong", -124, [1, 0]],
            "ImageULong": ["uint64", "DevULong", 234, [1, 0]],
            "ImageLong64": ["int64", "DevLong64", 234, [1, 0]],
            "ImageULong64": ["uint64", "DevULong64", 23, [1, 0]],
            "ImageFloat": ["float32", "DevFloat", 12.234, [1, 0], 1e-5],
            "ImageDouble": ["float64", "DevDouble", -2.456673e+02,
                            [1, 0], 1e-14],
            "ImageString": ["string", "DevString", "MyTrue", [1, 0]],
        }

        for k in arr:

            mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(
                1, 10), self.__rnd.randint(0, 3)]
            if arr[k][1] != "DevBoolean":
                arr[k][2] = [[arr[k][2] * self.__rnd.randint(0, 3)
                              for r in range(mlen[1])]
                             for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(1, 10)]
                if arr[k][1] == 'DevBoolean':
                    arr[k][2] = [[(True if self.__rnd.randint(0, 1) else False)
                                  for c in range(mlen[1])]
                                 for r in range(mlen[0])]

            arr[k][3] = [mlen[0], mlen[1]]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            dt = el.getData()
            self.checkData(dt, "IMAGE", arr[k][2], arr[k][1], arr[
                           k][3], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_client_image(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "ImageBoolean": ["bool", "DevBoolean", True, [1, 0],
                             "DevBoolean", False],
            "ImageUChar": ["uint8", "DevUChar", 23, [1, 0],
                           "DevLong64", 2],
            "ImageShort": ["int16", "DevShort", -123, [1, 0],
                           "DevLong64", -13],
            "ImageUShort": ["uint16", "DevUShort", 1234, [1, 0],
                            "DevLong64", 134],
            "ImageLong": ["int64", "DevLong", -124, [1, 0],
                          "DevLong64", -1213],
            "ImageULong": ["uint64", "DevULong", 234, [1, 0],
                           "DevLong64", 23],
            "ImageLong64": ["int64", "DevLong64", 234, [1, 0],
                            "DevLong64", 24],
            "ImageULong64": ["uint64", "DevULong64", 23, [1, 0],
                             "DevLong64", 2],
            "ImageFloat": ["float32", "DevFloat", 12.23, [1, 0],
                           "DevDouble", 1.234, 1e-5],
            "ImageDouble": ["float64", "DevDouble", -2.456673e+02, [1, 0],
                            "DevDouble", -2.4563e+02, 1e-14],
            "ImageString": ["string", "DevString", "MyTrue", [1, 0],
                            "DevString", "MyTsfdrue"],
        }

        for k in arr:

            mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(
                1, 10), self.__rnd.randint(0, 3)]
            if arr[k][1] != "DevBoolean":
                arr[k][2] = [[arr[k][2] * self.__rnd.randint(0, 3)
                              for r in range(mlen[1])] for c in range(mlen[0])]
                arr[k][5] = [[arr[k][5] * self.__rnd.randint(0, 3)
                              for r in range(mlen[1])] for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(1, 10)]
                if arr[k][1] == 'DevBoolean':
                    arr[k][2] = [[(True if self.__rnd.randint(0, 1) else False)
                                  for c in range(mlen[1])]
                                 for r in range(mlen[0])]
                    arr[k][5] = [[("true" if self.__rnd.randint(0, 1)
                                   else "false")
                                  for c in range(mlen[1])]
                                 for r in range(mlen[0])]

            arr[k][3] = [mlen[0], mlen[1]]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            dt = el.getData()
            self.checkData(dt, "IMAGE", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "ImageString":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][5]).replace("'", "\""))
            elif k == "ImageBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([a + ','
                                                  for a in row])[:-1] + "],"
                                  for row in arr[k][5]])[:-1] + ']')
            else:
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([str(a) + ','
                                                  for a in row])[:-1] + "],"
                                  for row in arr[k][5]])[:-1] + ']')

            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()

            if arr[k][1] == "DevBoolean":
                self.checkData(dt, "IMAGE",
                               [[Converters.toBool(a) for a in row]
                                for row in arr[k][5]],
                               arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(dt, "IMAGE", arr[k][5], arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "ImageString":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][5]).replace("'", "\""))
            elif k == "ImageBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([a + ','
                                                  for a in row])[:-1] + "],"
                                  for row in arr[k][5]])[:-1] + ']')
            else:
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([str(a) + ','
                                                  for a in row])[:-1] + "],"
                                  for row in arr[k][5]])[:-1] + ']')

            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()

            if arr[k][1] == "DevBoolean":
                self.checkData(dt, "IMAGE",
                               [[Converters.toBool(a) for a in row]
                                for row in arr[k][5]],
                               arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(dt, "IMAGE", arr[k][5], arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "ImageString":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][5]).replace("'", "\""))
            elif k == "ImageBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([a + ','
                                                  for a in row])[:-1] + "],"
                                  for row in arr[k][5]])[:-1] + ']')
            else:
                ljson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([str(a) + ','
                                                  for a in row])[:-1] + "],"
                                  for row in arr[k][5]])[:-1] + ']')

            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()

            if arr[k][1] == "DevBoolean":
                self.checkData(dt, "IMAGE",
                               [[Converters.toBool(a) for a in row]
                                for row in arr[k][5]],
                               arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(dt, "IMAGE", arr[k][5], arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            sclient = 'stestp09/testss/s1r228'
            if k == "ImageString":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][5]).replace("'", "\""))
                gjson = '{"data":{"%s":%s}}' % (
                    sclient, str(arr[k][2]).replace("'", "\""))
            elif k == "ImageBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join(
                        [a + ',' for a in row])[:-1] + "],"
                        for row in arr[k][5]])[:-1] + ']')
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([str(a).lower() + ','
                                                  for a in row])[:-1] + "],"
                                   for row in arr[k][2]])[:-1] + ']')
            else:
                ljson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([str(a) + ','
                                                  for a in row])[:-1] + "],"
                                   for row in arr[k][5]])[:-1] + ']')
                gjson = '{"data":{"%s":%s}}' % (
                    sclient,
                    '[' + "".join(['[' + ''.join([str(a) + ','
                                                  for a in row])[:-1] + "],"
                                   for row in arr[k][2]])[:-1] + ']')

            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()

            if arr[k][1] == "DevBoolean":
                self.checkData(dt, "IMAGE",
                               [[Converters.toBool(a) for a in row]
                                for row in arr[k][5]],
                               arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(dt, "IMAGE", arr[k][5], arr[k][4], arr[k][3],
                               None, None, arr[k][6]
                               if len(arr[k]) > 6 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_client_image_sar(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "ImageBoolean": ["bool", "DevBoolean", True, [1, 0],
                             "DevBoolean", False],
            "ImageUChar": ["uint8", "DevUChar", 23, [1, 0], "DevLong64", 2],
            "ImageShort": ["int16", "DevShort", -123, [1, 0], "DevLong64",
                           -13],
            "ImageUShort": ["uint16", "DevUShort", 1234, [1, 0], "DevLong64",
                            134],
            "ImageLong": ["int64", "DevLong", -124, [1, 0], "DevLong64",
                          -1213],
            "ImageULong": ["uint64", "DevULong", 234, [1, 0], "DevLong64", 23],
            "ImageLong64": ["int64", "DevLong64", 234, [1, 0], "DevLong64",
                            24],
            "ImageULong64": ["uint64", "DevULong64", 23, [1, 0], "DevLong64",
                             2],
            "ImageFloat": ["float32", "DevFloat", 12.23, [1, 0], "DevDouble",
                           1.234, 1e-5],
            "ImageDouble": ["float64", "DevDouble", -2.456673e+02, [1, 0],
                            "DevDouble", -2.4563e+02, 1e-14],
            "ImageString": ["string", "DevString", "MyTrue", [1, 0],
                            "DevString", "MyTsfdrue"],
        }

        for k in arr:

            mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(
                1, 10), self.__rnd.randint(0, 3)]
            if arr[k][1] != "DevBoolean":
                arr[k][2] = [[arr[k][2] * self.__rnd.randint(0, 3)
                              for r in range(mlen[1])] for c in range(mlen[0])]
                arr[k][5] = [[arr[k][5] * self.__rnd.randint(0, 3)
                              for r in range(mlen[1])] for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(1, 10)]
                if arr[k][1] == 'DevBoolean':
                    arr[k][2] = [[(True if self.__rnd.randint(0, 1) else False)
                                  for c in range(mlen[1])]
                                 for r in range(mlen[0])]
                    arr[k][5] = [[("true" if self.__rnd.randint(0, 1)
                                   else "false")
                                  for c in range(mlen[1])]
                                 for r in range(mlen[0])]

            arr[k][3] = [mlen[0], mlen[1]]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            dt = el.getData()
            self.checkData(dt, "IMAGE", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            # sclient = 'stestp09/testss/s1r228'
            if k == "ImageString":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][5]).replace("'", "\""))
            elif k == "ImageBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(
                        ['[' + ''.join([a + ',' for a in row])[:-1] + "],"
                         for row in arr[k][5]])[:-1] + ']')
            else:
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(
                        ['[' + ''.join([str(a) + ',' for a in row])[:-1] + "],"
                         for row in arr[k][5]])[:-1] + ']')

            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()

            if arr[k][1] == "DevBoolean":
                self.checkData(
                    dt, "IMAGE",
                    [[Converters.toBool(a) for a in row]
                     for row in arr[k][5]],
                    arr[k][4], arr[k][3],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(
                    dt, "IMAGE", arr[k][5], arr[k][4], arr[k][3],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            # sclient = 'stestp09/testss/s1r228'
            if k == "ImageString":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][5]).replace("'", "\""))
            elif k == "ImageBoolean":
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(['[' + ''.join(
                        [a + ',' for a in row])[:-1] + "],"
                        for row in arr[k][5]])[:-1] + ']')
            else:
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(['[' + ''.join(
                        [str(a) + ',' for a in row])[:-1] + "],"
                        for row in arr[k][5]])[:-1] + ']')

            self.assertEqual(el.setJSON(json.loads(gjson)), None)
            dt = el.getData()

            if arr[k][1] == "DevBoolean":
                self.checkData(
                    dt, "IMAGE",
                    [[Converters.toBool(a) for a in row]
                     for row in arr[k][5]],
                    arr[k][4], arr[k][3],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(
                    dt, "IMAGE", arr[k][5], arr[k][4], arr[k][3],
                    None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            # sclient = 'stestp09/testss/s1r228'
            if k == "ImageString":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][5]).replace("'", "\""))
            elif k == "ImageBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(['[' + ''.join(
                        [a + ',' for a in row])[:-1] + "],"
                        for row in arr[k][5]])[:-1] + ']')
            else:
                ljson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(['[' + ''.join(
                        [str(a) + ',' for a in row])[:-1] + "],"
                        for row in arr[k][5]])[:-1] + ']')

            gjson = '{}'
            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()

            if arr[k][1] == "DevBoolean":
                self.checkData(dt, "IMAGE",
                               [[Converters.toBool(a) for a in row]
                                for row in arr[k][5]],
                               arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(dt, "IMAGE", arr[k][5], arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'attribute'
            el.member.name = k
            el.client = 'stestp09/testss/s1r228/%s' % (k.lower())
            # sclient = 'stestp09/testss/s1r228'
            if k == "ImageString":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][5]).replace("'", "\""))
                gjson = '{"data":{"%s":%s}}' % (
                    el.client, str(arr[k][2]).replace("'", "\""))
            elif k == "ImageBoolean":
                ljson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(['[' + ''.join(
                        [a + ',' for a in row])[:-1] + "],"
                        for row in arr[k][5]])[:-1] + ']')
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(['[' + ''.join(
                        [str(a).lower() + ',' for a in row])[:-1] + "],"
                        for row in arr[k][2]])[:-1] + ']')
            else:
                ljson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(['[' + ''.join(
                        [str(a) + ',' for a in row])[:-1] + "],"
                        for row in arr[k][5]])[:-1] + ']')
                gjson = '{"data":{"%s":%s}}' % (
                    el.client,
                    '[' + "".join(['[' + ''.join(
                        [str(a) + ',' for a in row])[:-1] + "],"
                        for row in arr[k][2]])[:-1] + ']')

            self.assertEqual(
                el.setJSON(json.loads(gjson), json.loads(ljson)), None)
            dt = el.getData()

            if arr[k][1] == "DevBoolean":
                self.checkData(dt, "IMAGE",
                               [[Converters.toBool(a) for a in row]
                                for row in arr[k][5]],
                               arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

            else:
                self.checkData(dt, "IMAGE", arr[k][5], arr[k][4], arr[k][3],
                               None, None, arr[k][6] if len(arr[k]) > 6 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_image_group(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "ImageBoolean": ["bool", "DevBoolean", True, [1, 0]],
            "ImageUChar": ["uint8", "DevUChar", 23, [1, 0]],
            "ImageShort": ["int16", "DevShort", -123, [1, 0]],
            "ImageUShort": ["uint16", "DevUShort", 1234, [1, 0]],
            "ImageLong": ["int64", "DevLong", -124, [1, 0]],
            "ImageULong": ["uint64", "DevULong", 234, [1, 0]],
            "ImageLong64": ["int64", "DevLong64", 234, [1, 0]],
            "ImageULong64": ["uint64", "DevULong64", 23, [1, 0]],
            "ImageFloat": ["float32", "DevFloat", 12.234, [1, 0], 1e-5],
            "ImageDouble": ["float64", "DevDouble", -2.456673e+02,
                            [1, 0], 1e-14],
            "ImageString": ["string", "DevString", "MyTrue", [1, 0]],
        }

        arrb = {
            "ImageBoolean": ["bool", "DevBoolean", False, [1, 0]],
            "ImageUChar": ["uint8", "DevUChar", 13, [1, 0]],
            "ImageShort": ["int16", "DevShort", -113, [1, 0]],
            "ImageUShort": ["uint16", "DevUShort", 1114, [1, 0]],
            "ImageLong": ["int64", "DevLong", -121, [1, 0]],
            "ImageULong": ["uint64", "DevULong", 214, [1, 0]],
            "ImageLong64": ["int64", "DevLong64", 214, [1, 0]],
            "ImageULong64": ["uint64", "DevULong64", 13, [1, 0]],
            "ImageFloat": ["float32", "DevFloat", 11.214, [1, 0], 1e-5],
            "ImageDouble": ["float64", "DevDouble", -1.416673e+02,
                            [1, 0], 1e-14],
            "ImageString": ["string", "DevString", "M11rue", [1, 0]],
        }

        for k in arr:

            mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(
                1, 10), self.__rnd.randint(0, 3)]
            if arr[k][1] != "DevBoolean":
                arr[k][2] = [[arr[k][2] * self.__rnd.randint(0, 3)
                              for r in range(mlen[1])]
                             for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(1, 10)]
                if arr[k][1] == 'DevBoolean':
                    arr[k][2] = [[(True if self.__rnd.randint(0, 1) else False)
                                  for c in range(mlen[1])]
                                 for r in range(mlen[0])]

            arr[k][3] = [mlen[0], mlen[1]]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arrb:

            mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(
                1, 10), self.__rnd.randint(0, 3)]
            if arrb[k][1] != "DevBoolean":
                arrb[k][2] = [[arrb[k][2] * self.__rnd.randint(0, 3)
                               for r in range(mlen[1])]
                              for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(1, 10)]
                if arrb[k][1] == 'DevBoolean':
                    arrb[k][2] = [[(True if self.__rnd.randint(0, 1)
                                    else False)
                                   for c in range(mlen[1])]
                                  for r in range(mlen[0])]

            arrb[k][3] = [mlen[0], mlen[1]]
            self._simps2.dp.write_attribute(k, arrb[k][2])

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'attribute'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'attribute'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)

        dt = el[k].getData()
        dt = el2[k].getData()

        for k in arrb:
            self._simps.dp.write_attribute(k, arrb[k][2])
        for k in arr:
            self._simps2.dp.write_attribute(k, arr[k][2])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "IMAGE", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "IMAGE", arrb[k][2], arrb[k][1], arrb[k][3],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "IMAGE", arrb[k][2], arrb[k][1], arrb[k][3],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "IMAGE", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_image_group_noorder(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "ImageBoolean": ["bool", "DevBoolean", True, [1, 0]],
            "ImageUChar": ["uint8", "DevUChar", 23, [1, 0]],
            "ImageShort": ["int16", "DevShort", -123, [1, 0]],
            "ImageUShort": ["uint16", "DevUShort", 1234, [1, 0]],
            "ImageLong": ["int64", "DevLong", -124, [1, 0]],
            "ImageULong": ["uint64", "DevULong", 234, [1, 0]],
            "ImageLong64": ["int64", "DevLong64", 234, [1, 0]],
            "ImageULong64": ["uint64", "DevULong64", 23, [1, 0]],
            "ImageFloat": ["float32", "DevFloat", 12.234, [1, 0], 1e-5],
            "ImageDouble": ["float64", "DevDouble", -2.456673e+02, [1, 0],
                            1e-14],
            "ImageString": ["string", "DevString", "MyTrue", [1, 0]],
        }

        arrb = {
            "ImageBoolean": ["bool", "DevBoolean", False, [1, 0]],
            "ImageUChar": ["uint8", "DevUChar", 13, [1, 0]],
            "ImageShort": ["int16", "DevShort", -113, [1, 0]],
            "ImageUShort": ["uint16", "DevUShort", 1114, [1, 0]],
            "ImageLong": ["int64", "DevLong", -121, [1, 0]],
            "ImageULong": ["uint64", "DevULong", 214, [1, 0]],
            "ImageLong64": ["int64", "DevLong64", 214, [1, 0]],
            "ImageULong64": ["uint64", "DevULong64", 13, [1, 0]],
            "ImageFloat": ["float32", "DevFloat", 11.214, [1, 0], 1e-5],
            "ImageDouble": ["float64", "DevDouble", -1.416673e+02, [1, 0],
                            1e-14],
            "ImageString": ["string", "DevString", "M11rue", [1, 0]],
        }

        for k in arr:

            mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(
                1, 10), self.__rnd.randint(0, 3)]
            if arr[k][1] != "DevBoolean":
                arr[k][2] = [[arr[k][2] * self.__rnd.randint(0, 3)
                              for r in range(mlen[1])]
                             for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(1, 10)]
                if arr[k][1] == 'DevBoolean':
                    arr[k][2] = [[(True if self.__rnd.randint(0, 1) else False)
                                  for c in range(mlen[1])]
                                 for r in range(mlen[0])]

            arr[k][3] = [mlen[0], mlen[1]]
            self._simps.dp.write_attribute(k, arr[k][2])

        for k in arrb:

            mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(
                1, 10), self.__rnd.randint(0, 3)]
            if arrb[k][1] != "DevBoolean":
                arrb[k][2] = [[arrb[k][2] * self.__rnd.randint(0, 3)
                               for r in range(mlen[1])]
                              for c in range(mlen[0])]
            else:
                mlen = [self.__rnd.randint(1, 10), self.__rnd.randint(1, 10)]
                if arrb[k][1] == 'DevBoolean':
                    arrb[k][2] = [[(True if self.__rnd.randint(0, 1)
                                    else False)
                                   for c in range(mlen[1])]
                                  for r in range(mlen[0])]

            arrb[k][3] = [mlen[0], mlen[1]]
            self._simps2.dp.write_attribute(k, arrb[k][2])

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'attribute'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)
            dt = el[k].getData()

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'attribute'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)
            dt = el2[k].getData()

        dt = el[k].getData()
        dt = el2[k].getData()

        for k in arrb:
            self._simps.dp.write_attribute(k, arrb[k][2])
        for k in arr:
            self._simps2.dp.write_attribute(k, arr[k][2])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "IMAGE", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "IMAGE", arrb[k][2], arrb[k][1], arrb[k][3],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "IMAGE", arrb[k][2], arrb[k][1], arrb[k][3],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "IMAGE", arr[k][2], arr[k][1], arr[k][3],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_command(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "GetBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #            "GetUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "GetShort": ["ScalarShort", "int16", "DevShort", -123],
            "GetUShort": ["ScalarUShort", "uint16", "DevUShort", 1234],
            "GetLong": ["ScalarLong", "int64", "DevLong", -124],
            "GetULong": ["ScalarULong", "uint64", "DevULong", 234],
            "GetLong64": ["ScalarLong64", "int64", "DevLong64", 234],
            "GetULong64": ["ScalarULong64", "uint64", "DevULong64", 23],
            "GetFloat": ["ScalarFloat", "float32", "DevFloat", 12.234, 1e-5],
            "GetDouble": ["ScalarDouble", "float64", "DevDouble",
                          -2.456673e+02, 1e-14],
            "GetString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        for k in arr:
            print(k)
            self._simps.dp.write_attribute(arr[k][0], arr[k][3])
        print("ww")
        for k in arr:
            print(k)
            print("K1")
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'command'
            el.member.name = k
            print("K2")
            dt = el.getData()
            print("K3")
            self.checkData(dt, "SCALAR", arr[k][3], arr[k][2], [
                           1, 0], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)
            print("K4")

    # getData test
    # \brief It tests default settings
    def test_getData_command_lt(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "GetBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #            "GetUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "GetShort": ["ScalarShort", "int16", "DevShort", -123],
            "GetUShort": ["ScalarUShort", "uint16", "DevUShort", 1234],
            "GetLong": ["ScalarLong", "int64", "DevLong", -124],
            "GetULong": ["ScalarULong", "uint64", "DevULong", 234],
            "GetLong64": ["ScalarLong64", "int64", "DevLong64", 234],
            "GetULong64": ["ScalarULong64", "uint64", "DevULong64", 23],
            "GetFloat": ["ScalarFloat", "float32", "DevFloat", 12.234, 1e-5],
            "GetDouble": ["ScalarDouble", "float64", "DevDouble",
                          -2.456673e+02, 1e-14],
            "GetString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        for k in arr:
            self._simps.dp.write_attribute(arr[k][0], arr[k][3])

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'command'
            el.member.name = k.lower()
            dt = el.getData()
            self.checkData(dt, "SCALAR", arr[k][3], arr[k][2], [
                           1, 0], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_command_group(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "GetBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #            "GetUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "GetShort": ["ScalarShort", "int16", "DevShort", -123],
            "GetUShort": ["ScalarUShort", "uint16", "DevUShort", 1234],
            "GetLong": ["ScalarLong", "int64", "DevLong", -124],
            "GetULong": ["ScalarULong", "uint64", "DevULong", 234],
            "GetLong64": ["ScalarLong64", "int64", "DevLong64", 234],
            "GetULong64": ["ScalarULong64", "uint64", "DevULong64", 23],
            "GetFloat": ["ScalarFloat", "float32", "DevFloat", 12.234, 1e-5],
            "GetDouble": ["ScalarDouble", "float64", "DevDouble",
                          -2.456673e+02, 1e-14],
            "GetString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        arrb = {
            "GetBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #            "GetUChar":["ScalarUChar", "uint8", "DevUChar", 3],
            "GetShort": ["ScalarShort", "int16", "DevShort", -113],
            "GetUShort": ["ScalarUShort", "uint16", "DevUShort", 1114],
            "GetLong": ["ScalarLong", "int64", "DevLong", -121],
            "GetULong": ["ScalarULong", "uint64", "DevULong", 211],
            "GetLong64": ["ScalarLong64", "int64", "DevLong64", 211],
            "GetULong64": ["ScalarULong64", "uint64", "DevULong64", 13],
            "GetFloat": ["ScalarFloat", "float32", "DevFloat", 11.134, 1e-5],
            "GetDouble": ["ScalarDouble", "float64", "DevDouble",
                          -1.116673e+02, 1e-14],
            "GetString": ["ScalarString", "string", "DevString", "MyT11e"],
        }

        for k in arr:
            self._simps.dp.write_attribute(arr[k][0], arr[k][3])

        for k in arrb:
            self._simps2.dp.write_attribute(arrb[k][0], arrb[k][3])

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'command'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'command'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)

        dt = el[k].getData()
        dt = el2[k].getData()

        for k in arr:
            self._simps.dp.write_attribute(arrb[k][0], arrb[k][3])

        for k in arrb:
            self._simps2.dp.write_attribute(arr[k][0], arr[k][3])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arr[k][3], arr[k][2], [1, 0],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", arrb[k][3], arrb[k][2], [1, 0],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arrb[k][3], arrb[k][2], [1, 0],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", arr[k][3], arr[k][2], [1, 0],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_command_group_lt(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "GetBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #            "GetUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "GetShort": ["ScalarShort", "int16", "DevShort", -123],
            "GetUShort": ["ScalarUShort", "uint16", "DevUShort", 1234],
            "GetLong": ["ScalarLong", "int64", "DevLong", -124],
            "GetULong": ["ScalarULong", "uint64", "DevULong", 234],
            "GetLong64": ["ScalarLong64", "int64", "DevLong64", 234],
            "GetULong64": ["ScalarULong64", "uint64", "DevULong64", 23],
            "GetFloat": ["ScalarFloat", "float32", "DevFloat", 12.234, 1e-5],
            "GetDouble": ["ScalarDouble", "float64", "DevDouble",
                          -2.456673e+02, 1e-14],
            "GetString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        arrb = {
            "GetBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #            "GetUChar":["ScalarUChar", "uint8", "DevUChar", 3],
            "GetShort": ["ScalarShort", "int16", "DevShort", -113],
            "GetUShort": ["ScalarUShort", "uint16", "DevUShort", 1114],
            "GetLong": ["ScalarLong", "int64", "DevLong", -121],
            "GetULong": ["ScalarULong", "uint64", "DevULong", 211],
            "GetLong64": ["ScalarLong64", "int64", "DevLong64", 211],
            "GetULong64": ["ScalarULong64", "uint64", "DevULong64", 13],
            "GetFloat": ["ScalarFloat", "float32", "DevFloat", 11.134, 1e-5],
            "GetDouble": ["ScalarDouble", "float64", "DevDouble",
                          -1.116673e+02, 1e-14],
            "GetString": ["ScalarString", "string", "DevString", "MyT11e"],
        }

        for k in arr:
            self._simps.dp.write_attribute(arr[k][0], arr[k][3])

        for k in arrb:
            self._simps2.dp.write_attribute(arrb[k][0], arrb[k][3])

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'command'
            el[k].member.name = k.lower()
            self.assertEqual(el[k].setDataSources(pl), None)

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'command'
            el2[k].member.name = k.lower()
            self.assertEqual(el2[k].setDataSources(pl), None)

        dt = el[k].getData()
        dt = el2[k].getData()

        for k in arr:
            self._simps.dp.write_attribute(arrb[k][0], arrb[k][3])

        for k in arrb:
            self._simps2.dp.write_attribute(arr[k][0], arr[k][3])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arr[k][3], arr[k][2], [1, 0],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", arrb[k][3], arrb[k][2], [1, 0],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arrb[k][3], arrb[k][2], [1, 0],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", arr[k][3], arr[k][2], [1, 0],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_command_group_noorder(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "GetBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #            "GetUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "GetShort": ["ScalarShort", "int16", "DevShort", -123],
            "GetUShort": ["ScalarUShort", "uint16", "DevUShort", 1234],
            "GetLong": ["ScalarLong", "int64", "DevLong", -124],
            "GetULong": ["ScalarULong", "uint64", "DevULong", 234],
            "GetLong64": ["ScalarLong64", "int64", "DevLong64", 234],
            "GetULong64": ["ScalarULong64", "uint64", "DevULong64", 23],
            "GetFloat": ["ScalarFloat", "float32", "DevFloat", 12.234, 1e-5],
            "GetDouble": ["ScalarDouble", "float64", "DevDouble",
                          -2.456673e+02, 1e-14],
            "GetString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        arrb = {
            "GetBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #            "GetUChar":["ScalarUChar", "uint8", "DevUChar", 3],
            "GetShort": ["ScalarShort", "int16", "DevShort", -113],
            "GetUShort": ["ScalarUShort", "uint16", "DevUShort", 1114],
            "GetLong": ["ScalarLong", "int64", "DevLong", -121],
            "GetULong": ["ScalarULong", "uint64", "DevULong", 211],
            "GetLong64": ["ScalarLong64", "int64", "DevLong64", 211],
            "GetULong64": ["ScalarULong64", "uint64", "DevULong64", 13],
            "GetFloat": ["ScalarFloat", "float32", "DevFloat", 11.134, 1e-5],
            "GetDouble": ["ScalarDouble", "float64", "DevDouble",
                          -1.116673e+02, 1e-14],
            "GetString": ["ScalarString", "string", "DevString", "MyT11e"],
        }

        for k in arr:
            self._simps.dp.write_attribute(arr[k][0], arr[k][3])

        for k in arrb:
            self._simps2.dp.write_attribute(arrb[k][0], arrb[k][3])

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'command'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)
            dt = el[k].getData()

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'command'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)
            dt = el2[k].getData()

        dt = el[k].getData()
        dt = el2[k].getData()

        for k in arr:
            self._simps.dp.write_attribute(arrb[k][0], arrb[k][3])

        for k in arrb:
            self._simps2.dp.write_attribute(arr[k][0], arr[k][3])

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arr[k][3], arr[k][2], [1, 0],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", arrb[k][3], arrb[k][2], [1, 0],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", arrb[k][3], arrb[k][2], [1, 0],
                           None, None, arrb[k][4] if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", arr[k][3], arr[k][2], [1, 0],
                           None, None, arr[k][4] if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_dev_prop_group(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "DeviceBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #         "DeviceUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "DeviceShort": ["ScalarShort", "int16", "DevShort", -113],
            "DeviceUShort": ["ScalarUShort", "uint16", "DevUShort", 1134],
            "DeviceLong": ["ScalarLong", "int64", "DevLong", -111],
            "DeviceULong": ["ScalarULong", "uint64", "DevULong", 1134],
            #            "DeviceLong64":["ScalarLong64", "int64",
            #       "DevLong64", 234],
            #            "DeviceULong64":["ScalarULong64", "uint64",
            #                   "DevULong64", 23],
            #            "DeviceFloat":["ScalarFloat", "float32", "DevFloat",
            #             12.234, 1e-07],
            #            "DeviceDouble":["ScalarDouble", "float64",
            # "DevDouble", -1.456673e+02, 1e-14],
            "DeviceFloat": ["ScalarFloat", "float32", "DevFloat", 12.234],
            "DeviceDouble": ["ScalarDouble", "float64", "DevDouble",
                             -1.45e+02],
            "DeviceString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        arrb = {
            "DeviceBoolean": ["ScalarBoolean", "bool", "DevBoolean", False],
            #       "DeviceUChar":["ScalarUChar", "uint8", "DevUChar", 11],
            "DeviceShort": ["ScalarShort", "int16", "DevShort", -11],
            "DeviceUShort": ["ScalarUShort", "uint16", "DevUShort", 114],
            "DeviceLong": ["ScalarLong", "int64", "DevLong", -121],
            "DeviceULong": ["ScalarULong", "uint64", "DevULong", 214],
            #    "DeviceLong64":["ScalarLong64", "int64", "DevLong64", 214],
            #  "DeviceULong64":["ScalarULong64", "uint64", "DevULong64", 21],
            #  "DeviceFloat":["ScalarFloat", "float32", "DevFloat", 11.134,
            # 1e-07],
            #   "DeviceDouble":["ScalarDouble", "float64", "DevDouble",
            # -1.416673e+02, 1e-14],
            "DeviceFloat": ["ScalarFloat", "float32", "DevFloat", 11.134],
            "DeviceDouble": ["ScalarDouble", "float64", "DevDouble",
                             -1.41e+02],
            "DeviceString": ["ScalarString", "string", "DevString", "M11rue"],
        }

        prop = self._simps.dp.get_property(list(arr.keys()))
        for k in prop.keys():
            prop[k] = [arr[k][3]]
        self._simps.dp.put_property(prop)

        prop = self._simps2.dp.get_property(list(arrb.keys()))
        for k in prop.keys():
            prop[k] = [arrb[k][3]]
        self._simps2.dp.put_property(prop)

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'property'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'property'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)

        dt = el[k].getData()
        dt = el2[k].getData()

        prop = self._simps.dp.get_property(list(arrb.keys()))
        for k in prop.keys():
            prop[k] = [arrb[k][3]]
        self._simps.dp.put_property(prop)

        prop = self._simps2.dp.get_property(list(arr.keys()))
        for k in prop.keys():
            prop[k] = [arr[k][3]]
        self._simps2.dp.put_property(prop)

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", str(arr[k][3]),
                           'DevString', [1, 0], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", str(arrb[k][3]),
                           'DevString', [1, 0], None, None, arrb[k][4]
                           if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", str(arrb[k][3]),
                           'DevString', [1, 0], None, None, arrb[k][4]
                           if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", str(arr[k][3]),
                           'DevString', [1, 0], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_dev_prop_group_lt(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "DeviceBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #         "DeviceUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "DeviceShort": ["ScalarShort", "int16", "DevShort", -113],
            "DeviceUShort": ["ScalarUShort", "uint16", "DevUShort", 1134],
            "DeviceLong": ["ScalarLong", "int64", "DevLong", -111],
            "DeviceULong": ["ScalarULong", "uint64", "DevULong", 1134],
            # "DeviceLong64":["ScalarLong64", "int64", "DevLong64", 234],
            #  "DeviceULong64":["ScalarULong64", "uint64", "DevULong64", 23],
            # "DeviceFloat":["ScalarFloat", "float32", "DevFloat", 12.234,
            # 1e-07],
            #  "DeviceDouble":["ScalarDouble", "float64", "DevDouble",
            # -1.456673e+02, 1e-14],
            "DeviceFloat": ["ScalarFloat", "float32", "DevFloat", 12.234],
            "DeviceDouble": ["ScalarDouble", "float64", "DevDouble",
                             -1.45e+02],
            "DeviceString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        arrb = {
            "DeviceBoolean": ["ScalarBoolean", "bool", "DevBoolean", False],
            #         "DeviceUChar":["ScalarUChar", "uint8", "DevUChar", 11],
            "DeviceShort": ["ScalarShort", "int16", "DevShort", -11],
            "DeviceUShort": ["ScalarUShort", "uint16", "DevUShort", 114],
            "DeviceLong": ["ScalarLong", "int64", "DevLong", -121],
            "DeviceULong": ["ScalarULong", "uint64", "DevULong", 214],
            #  "DeviceLong64":["ScalarLong64", "int64", "DevLong64", 214],
            #  "DeviceULong64":["ScalarULong64", "uint64", "DevULong64", 21],
            #  "DeviceFloat":["ScalarFloat", "float32", "DevFloat", 11.134,
            #  1e-07],
            #  "DeviceDouble":["ScalarDouble", "float64", "DevDouble",
            # -1.416673e+02, 1e-14],
            "DeviceFloat": ["ScalarFloat", "float32", "DevFloat", 11.134],
            "DeviceDouble": ["ScalarDouble", "float64", "DevDouble",
                             -1.41e+02],
            "DeviceString": ["ScalarString", "string", "DevString", "M11rue"],
        }

        prop = self._simps.dp.get_property(list(arr.keys()))
        for k in prop.keys():
            prop[k] = [arr[k][3]]
        self._simps.dp.put_property(prop)

        prop = self._simps2.dp.get_property(list(arrb.keys()))
        for k in prop.keys():
            prop[k] = [arrb[k][3]]
        self._simps2.dp.put_property(prop)

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'property'
            el[k].member.name = k.lower()
            self.assertEqual(el[k].setDataSources(pl), None)

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'property'
            el2[k].member.name = k.lower()
            self.assertEqual(el2[k].setDataSources(pl), None)

        dt = el[k].getData()
        dt = el2[k].getData()

        prop = self._simps.dp.get_property(list(arrb.keys()))
        for k in prop.keys():
            prop[k] = [arrb[k][3]]
        self._simps.dp.put_property(prop)

        prop = self._simps2.dp.get_property(list(arr.keys()))
        for k in prop.keys():
            prop[k] = [arr[k][3]]
        self._simps2.dp.put_property(prop)

        for k in arr:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", str(arr[k][3]),
                           'DevString', [1, 0], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", str(arrb[k][3]),
                           'DevString', [1, 0], None, None, arrb[k][4]
                           if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", str(arrb[k][3]),
                           'DevString', [1, 0], None, None, arrb[k][4]
                           if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", str(arr[k][3]),
                           'DevString', [1, 0], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_dev_prop_group_noorder(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "DeviceBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #     "DeviceUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "DeviceShort": ["ScalarShort", "int16", "DevShort", -113],
            "DeviceUShort": ["ScalarUShort", "uint16", "DevUShort", 1134],
            "DeviceLong": ["ScalarLong", "int64", "DevLong", -111],
            "DeviceULong": ["ScalarULong", "uint64", "DevULong", 1134],
            #     "DeviceLong64":["ScalarLong64", "int64", "DevLong64", 234],
            #   "DeviceULong64":["ScalarULong64", "uint64", "DevULong64", 23],
            #   "DeviceFloat":["ScalarFloat", "float32", "DevFloat", 12.234,
            # 1e-07],
            #  "DeviceDouble":["ScalarDouble", "float64", "DevDouble",
            # -1.456673e+02, 1e-14],
            "DeviceFloat": ["ScalarFloat", "float32", "DevFloat", 12.234],
            "DeviceDouble": ["ScalarDouble", "float64", "DevDouble",
                             -1.45e+02],
            "DeviceString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        arrb = {
            "DeviceBoolean": ["ScalarBoolean", "bool", "DevBoolean", False],
            #    "DeviceUChar":["ScalarUChar", "uint8", "DevUChar", 11],
            "DeviceShort": ["ScalarShort", "int16", "DevShort", -11],
            "DeviceUShort": ["ScalarUShort", "uint16", "DevUShort", 114],
            "DeviceLong": ["ScalarLong", "int64", "DevLong", -121],
            "DeviceULong": ["ScalarULong", "uint64", "DevULong", 214],
            #    "DeviceLong64":["ScalarLong64", "int64", "DevLong64", 214],
            #   "DeviceULong64":["ScalarULong64", "uint64", "DevULong64", 21],
            #   "DeviceFloat":["ScalarFloat", "float32", "DevFloat", 11.134,
            # 1e-07],
            #   "DeviceDouble":["ScalarDouble", "float64", "DevDouble",
            # -1.416673e+02, 1e-14],
            "DeviceFloat": ["ScalarFloat", "float32", "DevFloat", 11.134],
            "DeviceDouble": ["ScalarDouble", "float64", "DevDouble",
                             -1.41e+02],
            "DeviceString": ["ScalarString", "string", "DevString", "M11rue"],
        }

        prop = self._simps.dp.get_property(list(arr.keys()))
        for k in prop.keys():
            prop[k] = [arr[k][3]]
        self._simps.dp.put_property(prop)

        prop = self._simps2.dp.get_property(list(arrb.keys()))
        for k in prop.keys():
            prop[k] = [arrb[k][3]]
        self._simps2.dp.put_property(prop)

        pl = pool()
        pl.counter = 1
        el = {}
        el2 = {}
        group = "CORE"
        group2 = "CORE2"
        for k in arr:
            el[k] = TangoSource()
            el[k].group = group
            el[k].device = 'stestp09/testss/s1r228'
            el[k].member.memberType = 'property'
            el[k].member.name = k
            self.assertEqual(el[k].setDataSources(pl), None)
            dt = el[k].getData()

        for k in arrb:
            el2[k] = TangoSource()
            el2[k].group = group2
            el2[k].device = 'stestp09/testss/s2r228'
            el2[k].member.memberType = 'property'
            el2[k].member.name = k
            self.assertEqual(el2[k].setDataSources(pl), None)
            dt = el2[k].getData()

        dt = el[k].getData()
        dt = el2[k].getData()

        prop = self._simps.dp.get_property(list(arrb.keys()))
        for k in prop.keys():
            prop[k] = [arrb[k][3]]
        self._simps.dp.put_property(prop)

        prop = self._simps2.dp.get_property(list(arr.keys()))
        for k in prop.keys():
            prop[k] = [arr[k][3]]
        self._simps2.dp.put_property(prop)

        for k in arr:
            dt = el[k].getData()
            self.checkData(
                dt, "SCALAR", str(arr[k][3]),
                'DevString', [1, 0], None, None, arr[k][4]
                if len(arr[k]) > 4 else 0)

        for k in arrb:
            dt = el2[k].getData()
            self.checkData(dt, "SCALAR", str(arrb[k][3]),
                           'DevString', [1, 0], None, None, arrb[k][4]
                           if len(arrb[k]) > 4 else 0)

        pl.counter = 2

        for k in arrb:
            dt = el[k].getData()
            self.checkData(dt, "SCALAR", str(arrb[k][3]),
                           'DevString', [1, 0], None, None, arrb[k][4]
                           if len(arrb[k]) > 4 else 0)

        for k in arr:
            dt = el2[k].getData()
            self.checkData(
                dt, "SCALAR", str(arr[k][3]),
                'DevString', [1, 0], None, None, arr[k][4] if len(arr[k]) > 4
                else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_dev_prop(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "DeviceBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #           "DeviceUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "DeviceShort": ["ScalarShort", "int16", "DevShort", -123],
            "DeviceUShort": ["ScalarUShort", "uint16", "DevUShort", 1234],
            "DeviceLong": ["ScalarLong", "int64", "DevLong", -124],
            "DeviceULong": ["ScalarULong", "uint64", "DevULong", 234],
            #    "DeviceLong64":["ScalarLong64", "int64", "DevLong64", 234],
            #    "DeviceULong64":["ScalarULong64", "uint64", "DevULong64", 23],
            "DeviceFloat": ["ScalarFloat", "float32", "DevFloat", 12.234],
            "DeviceDouble": ["ScalarDouble", "float64", "DevDouble",
                             -2.456673e+02],
            "DeviceString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'property'
            el.member.name = k
            dt = el.getData()
            dp = tango.DeviceProxy(el.device)
            self.assertTrue(ProxyHelper.wait(dp, 10000))
            self.checkData(
                dt, "SCALAR", dp.get_property([k])[k][0],
                'DevString', [1, 0], None, None, arr[k][4]
                if len(arr[k]) > 4 else 0)

    # getData test
    # \brief It tests default settings
    def test_getData_dev_prop_lt(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        arr = {
            "DeviceBoolean": ["ScalarBoolean", "bool", "DevBoolean", True],
            #           "DeviceUChar":["ScalarUChar", "uint8", "DevUChar", 23],
            "DeviceShort": ["ScalarShort", "int16", "DevShort", -123],
            "DeviceUShort": ["ScalarUShort", "uint16", "DevUShort", 1234],
            "DeviceLong": ["ScalarLong", "int64", "DevLong", -124],
            "DeviceULong": ["ScalarULong", "uint64", "DevULong", 234],
            #    "DeviceLong64":["ScalarLong64", "int64", "DevLong64", 234],
            #    "DeviceULong64":["ScalarULong64", "uint64", "DevULong64", 23],
            "DeviceFloat": ["ScalarFloat", "float32", "DevFloat", 12.234],
            "DeviceDouble": ["ScalarDouble", "float64", "DevDouble",
                             -2.456673e+02],
            "DeviceString": ["ScalarString", "string", "DevString", "MyTrue"],
        }

        for k in arr:
            el = TangoSource()
            el.device = 'stestp09/testss/s1r228'
            el.member.memberType = 'property'
            el.member.name = k.lower()
            dt = el.getData()
            dp = tango.DeviceProxy(el.device)
            self.assertTrue(ProxyHelper.wait(dp, 10000))
            self.checkData(dt, "SCALAR", dp.get_property([k])[k][0],
                           'DevString', [1, 0], None, None, arr[k][4]
                           if len(arr[k]) > 4 else 0)

    # isValid test
    # \brief It tests default settings
    def test_isValid(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        el = TangoSource()
        self.assertTrue(isinstance(el, object))
        self.assertEqual(el.isValid(), True)

    # constructor test
    # \brief It tests default settings
    def test_setDecoders_default(self):
        fun = sys._getframe().f_code.co_name
        print("Run: %s.%s() " % (self.__class__.__name__, fun))

        dname = 'writer'
        device = 'stestp09/testss/s1r228'
        # ctype = 'command'
        atype = 'attribute'
        # host = 'haso.desy.de'
        # port = '10000'
        encoding = 'UTF8'

        atts = {"type": "TANGO"}
        # name = "myRecord"
        # wjson = json.loads(
        #     '{"datasources":{"CL":"ClientSource.ClientSource"}}')
        gjson = json.loads('{"data":{"myRecord":"1"}}')

        el = EField(self._fattrs, None)
        ds = DataSourceFactory(atts, el)
        self.assertTrue(isinstance(ds, Element))
        self.assertEqual(ds.tagName, "datasource")
        self.assertEqual(ds._tagAttrs, atts)
        self.assertEqual(ds.content, [])
        self.assertEqual(ds.doc, "")
        self.assertEqual(ds.last, el)
        self.assertEqual(ds.setDataSources(DataSourcePool()), None)
        self.assertEqual(ds.store(
            ["<datasource type='TANGO'>",
             "<record name='%s'/> <device name='%s' encoding='%s'/>" % (
                 dname, device, encoding),
             "</datasource>"], gjson), None)
        self.assertEqual(type(ds.last.source), TangoSource)
        self.assertEqual(ds.last.source.member.name, dname)
        self.assertEqual(ds.last.source.device, device)
        self.assertEqual(ds.last.source.member.encoding, encoding)
        self.assertEqual(
            ds.last.source.__str__(),
            " TANGO Device %s : %s (%s)" % (device, dname, atype))
        self.assertEqual(len(ds.last.tagAttributes), 1)
        self.assertEqual(
            ds.last.tagAttributes["nexdatas_source"],
            (
                'NX_CHAR',
                "<datasource type='TANGO'><record name='writer'/> "
                "<device name='stestp09/testss/s1r228' encoding='UTF8'/>"
                "</datasource>"
            )
        )


if __name__ == '__main__':
    unittest.main()
