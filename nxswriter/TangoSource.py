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
#

""" Definitions of TANGO datasource """

import sys
import time
import threading
import socket
import math
import os
import ipaddress
import xml.etree.ElementTree as et
from lxml.etree import XMLParser

from .Types import NTP

from .DataSources import DataSource
from .Errors import (PackageError, DataSourceSetupError)


try:
    try:
        import tango
    except Exception:
        import PyTango as tango
    #: (:obj:`str`) global variable if tango module installed
    PYTANGO_AVAILABLE = True
except ImportError as e:
    PYTANGO_AVAILABLE = False
    sys.stdout.write("PYTANGO not available: %s" % e)
    sys.stdout.flush()


class ProxyTools(object):

    """ tools for proxy
    """

    @classmethod
    def proxySetup(cls, device, streams=None, maxcount=10):
        """ sets the Tango proxy up

        :param device: tango device
        :type device: :obj:`str`
        :param streams: tango-like steamset class
        :type streams: :class:`StreamSet` or :class:`tango.LatestDeviceImpl`
        :param maxcount: a number of tries
        :type maxcount: :obj:`int`
        :returns: proxy if proxy is set up
        :rtype: :class:`tango.DeviceProxy`
        """
        found = False
        cnt = 0

        try:
            proxy = tango.DeviceProxy(device)
            proxy.set_source(tango.DevSource.DEV)

        except Exception:
            if streams:
                streams.error(
                    "ProxyTools.proxySetup() - "
                    "Cannot connect to %s " % device,
                    std=False)
            raise

        while not found and cnt < maxcount:
            if cnt > 1:
                time.sleep(0.01)
            try:
                proxy.ping()
                found = True
            except Exception:
                time.sleep(0.01)
                found = False
            cnt += 1
        if found:
            return proxy

    @classmethod
    def isProxyValid(cls, proxy):
        """ checks if proxy is valid

        :param proxy: tango proxy
        :type proxy: :class:`tango.DeviceProxy`
        :returns: True if proxy is valid else false
        :rtype: :obj:`bool`

        """
        failed = True
        try:
            proxy.ping()
            failed = False
        except Exception:
            failed = True
        return not failed


#: (:obj:`dict` <:obj:`str`, (:obj:`str`, :obj:`float`)>) full host names
#:    with their lookup times
_FQDNS = {}

#: (:obj:`float`) time in seconds of a cached full host name
FQDN_CACHE_TIME = 3600.0

#: (:obj:`float`) time in seconds of a cached lookup which gave the host
#:    name itself, e.g. a host without a domain or a failed lookup
FQDN_SHORT_CACHE_TIME = 60.0

#: (:obj:`int`) maximal number of cached full host names
FQDN_CACHE_SIZE = 256

#: (:class:`threading.Lock`) lock of the cached host names
_FQDN_LOCK = threading.Lock()


def splitHostPort(hostport):
    """ splits a tango host into the host and the port, also of an IPv6
    address in brackets, e.g. ``[fd00::1]:10000``

    :param hostport: tango host with the port
    :type hostport: :obj:`str`
    :returns: host without brackets and port
    :rtype: (:obj:`str`, :obj:`str`)
    """
    hostport = (hostport or "").strip()
    if hostport.startswith("["):
        host, _, rest = hostport[1:].partition("]")
        return host, rest[1:] if rest.startswith(":") else ""
    host, _, port = hostport.partition(":")
    return host, port


def plainHost(host):
    """ host name, or an IPv6 address without brackets

    :param host: host name or address, e.g. ``[fd00::1]``
    :type host: :obj:`str`
    :returns: host without brackets
    :rtype: :obj:`str`
    """
    return host.strip()[1:-1] if host and host.strip().startswith("[") \
        and host.strip().endswith("]") else host


def joinHostPort(host, port):
    """ joins a host and a port, an IPv6 address in brackets

    :param host: host name or address
    :type host: :obj:`str`
    :param port: port
    :type port: :obj:`str`
    :returns: tango host with the port
    :rtype: :obj:`str`
    """
    if host and ":" in host:
        host = "[%s]" % host
    return "%s:%s" % (host, port)


def isIP(host):
    """ checks if a host is an IP address

    :param host: host name
    :type host: :obj:`str`
    :returns: if an IP address
    :rtype: :obj:`bool`
    """
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def shortHost(host):
    """ short host name, or an IP address as it is

    :param host: host name
    :type host: :obj:`str`
    :returns: short host name
    :rtype: :obj:`str`
    """
    if not host or isIP(host):
        return host
    return host.split(".")[0]


def _getfqdn(host):
    """ full host name, cached for :data:`FQDN_CACHE_TIME`; a lookup which
    gives the host name itself, i.e. of a host without a domain or a
    failed one, only for :data:`FQDN_SHORT_CACHE_TIME`; IP addresses as
    they are

    :param host: host name
    :type host: :obj:`str`
    :returns: full host name
    :rtype: :obj:`str`
    """
    if not host or isIP(host):
        return host
    now = time.time()

    def valid(item):
        fqdn, then = item[1]
        ttl = FQDN_CACHE_TIME if fqdn != item[0] else FQDN_SHORT_CACHE_TIME
        return now - then < ttl

    with _FQDN_LOCK:
        cached = _FQDNS.get(host)
        if cached is not None and valid((host, cached)):
            return cached[0]
    fqdn = socket.getfqdn(host) or host
    with _FQDN_LOCK:
        if host not in _FQDNS and len(_FQDNS) >= FQDN_CACHE_SIZE:
            # the expired names, or the oldest one
            for key in [item[0] for item in _FQDNS.items()
                        if not valid(item)]:
                _FQDNS.pop(key, None)
            if len(_FQDNS) >= FQDN_CACHE_SIZE:
                oldest = min(_FQDNS.items(), key=lambda item: item[1][1])
                _FQDNS.pop(oldest[0], None)
        _FQDNS[host] = (fqdn, now)
    return fqdn


def _clearfqdns():
    """ clears the cached full host names
    """
    with _FQDN_LOCK:
        _FQDNS.clear()


_getfqdn.cache_clear = _clearfqdns


def defaultTangoHosts():
    """ provides the default tango hosts, i.e. of TANGO_HOST or of the
    tango database

    :returns: hosts and ports ``[(host, port)]``
    :rtype: :obj:`list` < (:obj:`str`, :obj:`str`) >
    """
    tangohost = os.environ.get("TANGO_HOST", "")
    if not tangohost and PYTANGO_AVAILABLE:
        # e.g. of /etc/tangorc, looked up once, after a failure again
        # after DBHOST_RETRY_TIME
        with _DBHOST_LOCK:
            now = time.time()
            if _DBHOST.get("host") is None or (
                    not _DBHOST["host"] and
                    now - _DBHOST.get("time", 0) >= DBHOST_RETRY_TIME):
                try:
                    db = tango.Database()
                    host = "%s:%s" % (db.get_db_host(), db.get_db_port())
                except Exception:
                    host = ""
                _DBHOST.update({"host": host, "time": now})
            tangohost = _DBHOST["host"]
    hosts = []
    for elem in tangohost.split(","):
        host, port = splitHostPort(elem.strip())
        if host.strip():
            hp = (host.strip(), port.strip() or "10000")
            if hp not in hosts:
                hosts.append(hp)
    return hosts


def defaultTangoHost():
    """ provides the default tango host, i.e. the first one of TANGO_HOST
    or of the tango database

    :returns: host and port or None, None
    :rtype: (:obj:`str`, :obj:`str`)
    """
    hosts = defaultTangoHosts()
    return hosts[0] if hosts else (None, None)


#: (:class:`threading.Lock`) lock of the tango host of the database
_DBHOST_LOCK = threading.Lock()


#: (:obj:`dict` <:obj:`str`, `any`>) tango host of the database without
#:    TANGO_HOST with its lookup time
_DBHOST = {}

#: (:obj:`float`) time in seconds after which a failed lookup of the tango
#:    database host is tried again
DBHOST_RETRY_TIME = 60.0


def deviceTangoHost(device, hostname=None, port=None):
    """ provides the tango host of a device which is read: of the hostname
    and the port, of the device name, or the default tango host

    :param device: device name, e.g. ``host:port/domain/family/member``
    :type device: :obj:`str`
    :param hostname: host name of the datasource
    :type hostname: :obj:`str`
    :param port: port of the datasource
    :type port: :obj:`str`
    :returns: host and port or None, None
    :rtype: (:obj:`str`, :obj:`str`)
    """
    if hostname and port:
        return plainHost(hostname), port
    name = (device or "").strip()
    if name.lower().startswith("tango://"):
        name = name[8:]
    first, sep, rest = name.partition("/")
    if sep and ":" in first and rest.count("/") >= 2:
        host, dport = splitHostPort(first)
        if host:
            return host, dport or "10000"
    return defaultTangoHost()


def splitClientSource(source):
    """ splits a client source into its tango host and the rest

    :param source: client source, e.g. tango://host:port/device/attribute
    :type source: :obj:`str`
    :returns: tango host with the port, 10000 by default, None for a
              source without host, and the device with the attribute
    :rtype: (:obj:`str`, :obj:`str`)
    """
    src = source.strip()
    if src.lower().startswith("tango://"):
        src = src[8:]
    first, sep, rest = src.partition("/")
    if sep and ":" in first:
        return first, rest
    if first and rest.count("/") == 3:
        # host/domain/family/member/attribute
        return "%s:10000" % first, rest
    return None, src


def clientKeys(source, host=None, port=None, hosts=None):
    """ JSON keys of a client source, e.g. of a Sardana pool element:
    with and without 'tango://', with the given, the short and the full
    host name, with the attribute name as it is and in lower case, and
    the device name without the attribute

    :param source: client source,
        e.g. haspp08mono:10000/expchan/tangoattributectctrl/35/value;
        the device name without the attribute only for the attributes
        of :data:`VALUE_ATTRIBUTES`
    :type source: :obj:`str`
    :param host: tango host of a source without host, e.g. of the device
    :type host: :obj:`str`
    :param port: tango port of a source without host
    :type port: :obj:`str`
    :param hosts: further tango hosts ``[(host, port)]`` of a source
        without host, e.g. the default tango host
    :type hosts: :obj:`list` < (:obj:`str`, :obj:`str`) >
    :returns: JSON keys
    :rtype: :obj:`list` <:obj:`str`>
    """
    tangohost, rest = splitClientSource(source)
    src = "%s/%s" % (tangohost, rest) if tangohost else rest
    if tangohost:
        tangohosts = [splitHostPort(tangohost)]
    else:
        # Sardana keys have the tango host
        tangohosts = [(hst, prt or "10000")
                      for hst, prt in [(host, port)] + list(hosts or [])
                      if hst]
    names = []
    for hostname, hport in tangohosts:
        hsts = [hostname]
        if not isIP(hostname):
            # the short and the full host name
            short = shortHost(hostname)
            hsts.append(short)
            if short == hostname:
                # a given full name is not changed, e.g. to a host with
                # this short name in the local domain
                try:
                    hsts.append(_getfqdn(short))
                except Exception:
                    pass
        for hst in hsts:
            name = "%s/%s" % (joinHostPort(hst, hport), rest)
            if hst and name not in names:
                names.append(name)
    if src not in names:
        names.append(src)
    keys = []

    def add(key):
        for full in (key, "tango://%s" % key):
            if full not in keys:
                keys.append(full)

    for name in names:
        head, _, attr = name.rpartition("/")
        add(name)
        if head:
            add("%s/%s" % (head, attr.lower()))
        add(name.lower())
    # the device name without the attribute, as for __CLIENT__ datasources,
    # only for the value attribute of a pool element, i.e. its main value
    for name in names:
        head, _, attr = name.rpartition("/")
        if head.count("/") >= 2 and attr.lower() in VALUE_ATTRIBUTES:
            add(head)
            add(head.lower())
    return keys


#: (:obj:`float`) maximal time in seconds without direct reads of a device
#:    for failed scan values, after a failed one
DEVICE_RETRY_TIME = 60.0

#: (:obj:`float`) this time in durations of the failed read, i.e. a device
#:    which fails at once is read again in the next step
DEVICE_RETRY_FACTOR = 10.0

#: (:obj:`list` <:obj:`str`>) attributes of the main values of Sardana pool
#:    elements, whose values have also the device names as JSON keys
VALUE_ATTRIBUTES = ["value", "position"]


class TangoSource(DataSource):

    """ Tango data source
    """

    def __init__(self, streams=None, name=None):
        """ constructor

        :brief: It cleans all member variables
        :param streams: tango-like steamset class
        :type streams: :class:`StreamSet` or :class:`tango.LatestDeviceImpl`
        :param name: datasource name
        :type name: :obj:`str`
        """

        DataSource.__init__(self, streams=streams, name=name)
        #: (:class:`TgMember`) Tango device member
        self.member = TgMember(None, streams=self._streams)
        #: (:class:`TgGroup`) datasource tango group
        self.group = None
        #: (:obj:`str`) full device name
        self.device = None

        #: (:class:`TgGroup`) global tango group for TANGO datasources
        self.__tngrp = None
        #: (:class:`nxswriter.DataSourcePool.DataSourcePool`) datasource pool
        self.__pool = None
        #: (:class:`tango.DeviceProxy`) device proxy
        self.__proxy = None

        #: (:obj:`dict` <:obj:`str` , :obj:`dict` <:obj:`str`, any>>) \
        #:     the current  static JSON object
        self.__globalJSON = None
        #: (:obj:`dict` <:obj:`str` , :obj:`dict` <:obj:`str`, any>>) \
        #:     the current  dynamic JSON object
        self.__localJSON = None

        #: (:class:`nxswriter.DecoderPool.DecoderPool`) decoder pool
        self.__decoders = None
        #: (:obj:`str`) client datasource for mixed CLIENT/TANGO mode
        self.client = None
        #: (:obj:`str`) client datasource for mixed CLIENT/TANGO mode with fqdn
        self.fullclient = None
        #: (:obj:`list` <:obj:`str`>) client sources of the <client> tags,
        #:  e.g. of the Sardana pool element which reads the same attribute
        self.clientsources = []
        #: (:obj:`list` <:obj:`str`>) JSON keys of the client sources
        self.__clientkeys = []
        #: (:obj:`set` <:obj:`str`>) JSON keys with values which cannot be
        #:  used, reported once
        self.__warned = set()
        #: (:obj:`bool`) NaN is a scan value, e.g. of a pseudo counter, and
        #:  not a failed read, as for fields without NaN or not scalar ones
        self.nanvalues = True
        #: (:obj:`bool`) a failed read in the step data
        self.__failedstep = False
        #: (:obj:`float`) time of the next direct read after a failed one
        #:  for a placeholder
        self.__retrytime = 0

    def __str__(self):
        """ self-description

        :returns: self-describing string
        :rtype: :obj:`str`
        """

        return " TANGO Device %s : %s (%s)" % (
            self.device, self.member.name, self.member.memberType)

    def setJSON(self, globalJSON, localJSON=None):
        """ sets JSON string

        :brief: It sets the currently used  JSON string
        :param globalJSON: static JSON string
        :type globalJSON: \
        :     :obj:`dict` <:obj:`str` , :obj:`dict` <:obj:`str`, any>>
        :param localJSON: dynamic JSON string
        :type localJSON: \
        :     :obj:`dict` <:obj:`str`, :obj:`dict` <:obj:`str`, any>>
        """
        self.__globalJSON = globalJSON
        self.__localJSON = localJSON

    def setup(self, xml):
        """ sets the parrameters up from xml

        :param xml:  datasource parameters
        :type xml: :obj:`str`
        """
        xml = bytes(xml, "UTF-8")
        root = et.fromstring(xml, parser=XMLParser(collect_ids=False))
        rec = root.find("record")
        name = None
        if rec is not None:
            name = rec.get("name")
        if not name:
            if self._streams:
                self._streams.error(
                    "TangoSource::setup() - "
                    "Tango record name not defined: %s" % xml,
                    std=False)

            raise DataSourceSetupError(
                "Tango record name not defined: %s" % xml)
        dv = root.find("device")
        device = None
        client = False
        if dv is not None:
            device = dv.get("name")
            hostname = dv.get("hostname")
            port = dv.get("port")
            group = dv.get("group")
            encoding = dv.get("encoding")
            memberType = dv.get("member")
            if not memberType or memberType not in [
                    "attribute", "command", "property"]:
                memberType = "attribute"
            if group != '__CLIENT__':
                self.group = group
            else:
                client = True
            self.member = TgMember(
                name, memberType, encoding, streams=self._streams)
        if not device:
            if self._streams:
                self._streams.error(
                    "TangoSource::setup() - "
                    "Tango device name not defined: %s" % xml,
                    std=False)

            raise DataSourceSetupError(
                "Tango device name not defined: %s" % xml)
        # a value of a scan with these JSON keys, e.g. of the Sardana pool
        # element, is taken instead of reading the device
        self.clientsources = [
            cl.get("source").strip() for cl in root.findall("client")
            if (cl.get("source") or "").strip()]
        self.__clientkeys = []
        # sources without host: the tango host of the device which is
        # read, i.e. of the hostname and the port, of the device name or
        # the default one, and the default tango host, e.g. of the pool
        khost, kport, khosts = None, None, []
        self.__warned = set()
        self.__retrytime = 0
        if any(splitClientSource(source)[0] is None
               for source in self.clientsources):
            khost, kport = deviceTangoHost(device, hostname, port)
            # all hosts of TANGO_HOST, e.g. h1:10000,h2:10000
            khosts = [hp for hp in defaultTangoHosts()
                      if hp != (khost, kport)]
        for source in self.clientsources:
            for key in clientKeys(source, khost, kport, khosts):
                if key not in self.__clientkeys:
                    self.__clientkeys.append(key)
        if self.__clientkeys and self.group:
            # the device is read only without a scan value, on its own
            if self._streams:
                self._streams.warn(
                    "TangoSource::setup() - "
                    "%s/%s with a client source is not read together with "
                    "its group %s" % (device, name, self.group))
            self.group = None

        ehostname = hostname
        eport = port
        edevice = device
        if hostname and port and device:
            self.device = "%s:%s/%s" % (ehostname,
                                        eport, edevice)
        elif device:
            self.device = "%s" % (edevice)

        # with a client source the device is connected only when it is read
        try:
            if not self.__clientkeys:
                self.__proxy = ProxyTools.proxySetup(
                    self.device, streams=self._streams)
        except Exception:
            if self._streams:
                self._streams.error(
                    "TangoSource::setup() - "
                    "Cannot connect to: %s \ndefined by %s"
                    % (self.device, xml))

        if not self.__proxy and not self.__clientkeys:
            if self._streams:
                self._streams.error(
                    "TangoSource::setup() - "
                    "Cannot connect to: %s \ndefined by %s"
                    % (self.device, xml))
            # to make canfail works
            # raise DataSourceSetupError(
            #     "Cannot connect to: %s \ndefined by %s" % (self.device, xml))
        host = None
        if port and device and client:
            try:
                proxy = self.__proxy
                if proxy is None and PYTANGO_AVAILABLE and \
                        self.__clientkeys:
                    # with a client source the device is not connected:
                    # the database host of the device as before, without
                    # waiting for the device; the proxy is kept for a read
                    # of the device, which is retried with proxySetup
                    proxy = tango.DeviceProxy(self.device)
                    # no polled values, as in proxySetup
                    proxy.set_source(tango.DevSource.DEV)
                    self.__proxy = proxy
                host = shortHost(proxy.get_db_host())
            except Exception:
                if ehostname:
                    host = shortHost(plainHost(ehostname))
                else:
                    host = shortHost(defaultTangoHost()[0] or "") or None
        if host and eport and device and client:
            host = plainHost(host)
            self.client = "%s/%s/%s" % (
                joinHostPort(host, eport), edevice, name.lower()
            )
            self.fullclient = "%s/%s/%s" % (
                joinHostPort(_getfqdn(host), eport), edevice, name.lower()
            )

    def setDecoders(self, decoders):
        """ sets the used decoders

        :param decoders: pool to be set
        :type decoders: :class:`nxswriter.DecoderPool.DecoderPool`
        """
        self.__decoders = decoders

    def __clientnames(self, fullclient):
        """ JSON keys of the datasource itself in the mixed CLIENT/TANGO mode

        :param fullclient: data key name
        :type fullclient: :obj:`str`
        :returns: data key names
        :rtype: :obj:`list` <:obj:`str`>
        """
        fclient = "/".join((fullclient or "").split('/')[:-1])
        sclient = "/".join(self.client.split('/')[:-1])

        clients = [
            "tango://%s" % fullclient,
            fullclient,
            fclient,
            "tango://%s" % fclient,
            "tango://%s" % self.client,
            self.client,
            sclient,
            "tango://%s" % sclient
        ]
        if self._name:
            clients.append(self._name)
        return clients

    def __tryclient(self, fullclient):
        """ data provider from client

        :param fullclient: data key name
        :type fullclient: :obj:`str:obj:`
        :returns: dictionary with collected data
        :rtype: {'rank': :obj:`str`, 'value': any, 'tangoDType': :obj:`str`, \
        :        'shape': :obj:`list` <int>, 'encoding': :obj:`str`, \
        :        'decoders': :obj:`str`}
        """
        res = None
        clients = self.__clientnames(fullclient)
        # print(clients)
        try:
            res = self._getJSONData(
                clients,
                self.__globalJSON, self.__localJSON)
        except Exception:
            res = None
        return res

    def __clientdata(self, names):
        """ data provider of the client sources: all names in the data of
        the step first, then in the global data; placeholders of failed
        reads, i.e. None or NaN if it is not a value of the field, see
        :attr:`nanvalues`, and values which cannot be used are
        skipped; after a placeholder or a value which cannot be used of a
        client source in the step the global values of the client sources
        are not used, but the global values of the own keys of the
        datasource, e.g. of a __CLIENT__ datasource, are used as before
        the client sources; strings, e.g. value references, are passed
        on as for CLIENT datasources

        :param names: data key names
        :type names: :obj:`list` <:obj:`str`>
        :returns: dictionary with collected data or None
        :rtype: {'rank': :obj:`str`, 'value': any, 'tangoDType': :obj:`str`, \
        :        'shape': :obj:`list` <int>, 'encoding': :obj:`str`, \
        :        'decoders': :obj:`str`}
        """
        failed = False
        self.__failedstep = False
        for js in (self.__localJSON, self.__globalJSON):
            data = js.get("data") if isinstance(js, dict) else None
            if not isinstance(data, dict):
                continue
            for name in names:
                if name not in data:
                    continue
                if failed and js is self.__globalJSON and \
                        name in self.__clientkeys:
                    # a failed read of the client source in the step: not
                    # an older global value of the client source; a global
                    # value of the own keys is used as before
                    continue
                value = data[name]
                if value is None or (
                        not self.nanvalues and
                        isinstance(value, float) and math.isnan(value)):
                    if js is self.__localJSON:
                        if name in self.__clientkeys:
                            failed = True
                        self.__failedstep = True
                    continue
                error = None
                try:
                    res = self._getJSONData([name], None, {"data": {
                        name: value}})
                except Exception as e:
                    res = None
                    error = e
                if res is not None:
                    return res
                # the next key, not an older global value of the client
                # sources
                if js is self.__localJSON and name in self.__clientkeys:
                    failed = True
                    self.__failedstep = True
                if self._streams and name not in self.__warned:
                    # once per key, e.g. not at each step
                    self.__warned.add(name)
                    self._streams.warn(
                        "TangoSource::getData() - "
                        "The value of %s cannot be used%s" % (
                            name, ": %s" % error if error else ""))
        return None

    def __readfallback(self):
        """ data of a step with a failed read of the scan value: the device,
        which is probably not available, is read once without waiting for
        it; after a slow failure, e.g. a timeout, the next steps do not read
        it for :data:`DEVICE_RETRY_FACTOR` times its duration

        :returns: dictionary with collected data of the device
        :rtype: {'rank': :obj:`str`, 'value': any, 'tangoDType': :obj:`str`, \
        :        'shape': :obj:`list` <int>, 'encoding': :obj:`str`, \
        :        'decoders': :obj:`str`}
        """
        message = "%s/%s cannot be read for a failed scan value of %s" % (
            self.device, self.member.name, ", ".join(self.clientsources))
        start = time.time()
        if PYTANGO_AVAILABLE and start >= self.__retrytime:
            try:
                if not self.__proxy:
                    self.__proxy = ProxyTools.proxySetup(
                        self.device, streams=self._streams, maxcount=1)
                if not self.__proxy:
                    raise DataSourceSetupError("no connection")
                self.member.getData(self.__proxy)
                return self.member.getValue(self.__decoders)
            except Exception as e:
                now = time.time()
                self.__retrytime = now + min(
                    DEVICE_RETRY_FACTOR * (now - start), DEVICE_RETRY_TIME)
                message = "%s: %s" % (message, str(e))
        # also for canfail fields, which are marked as failed
        raise DataSourceSetupError(message)

    def __connect(self):
        """ connects the device, with a clear error, e.g. of a datasource
        with client sources without a scan value
        """
        error = None
        try:
            self.__proxy = ProxyTools.proxySetup(
                self.device, streams=self._streams)
        except Exception as e:
            # e.g. a device which is not defined
            if not self.__clientkeys:
                raise
            self.__proxy = None
            error = e
        if not self.__proxy:
            message = "Setting up lasts to long: %s" % self.device
            if error is not None:
                message = "Cannot connect to %s: %s" % (self.device, error)
            if self.__clientkeys:
                # connected only without a scan value
                message += " (no scan value of %s)" % ", ".join(
                    self.clientsources)
            if self._streams:
                self._streams.error(
                    "TangoSource::getData() - %s" % message, std=False)
            raise DataSourceSetupError(message)

    def getData(self):
        """ data provider

        :returns: dictionary with collected data
        :rtype: {'rank': :obj:`str`, 'value': any, 'tangoDType': :obj:`str`, \
        :        'shape': :obj:`list` <int>, 'encoding': :obj:`str`, \
        :        'decoders': :obj:`str`}
        """
        if self.__clientkeys:
            # the client sources, then the own client keys
            names = list(self.__clientkeys)
            if self.client:
                for fullclient in (self.fullclient,
                                   (self.fullclient or "").lower()):
                    if fullclient:
                        for name in self.__clientnames(fullclient):
                            if name not in names:
                                names.append(name)
            res = self.__clientdata(names)
            if res is not None:
                return res
            if self.__failedstep:
                return self.__readfallback()
        elif self.client:
            res = self.__tryclient(self.fullclient)
            if res is not None:
                return res
            if self.fullclient is not None:
                res = self.__tryclient(self.fullclient.lower())
                if res is not None:
                    return res
        if not PYTANGO_AVAILABLE:
            if self._streams:
                self._streams.error(
                    "TangoSource::getData() - "
                    "Support for tango datasources not available",
                    std=False)

            raise PackageError(
                "Support for tango datasources not available")

        if self.device and self.member.memberType and self.member.name:
            if not self.__proxy:
                self.__connect()
            try:
                if self.group is None:
                    self.member.getData(self.__proxy)
                else:
                    if not hasattr(self.__tngrp, "getData"):
                        if self._streams:
                            self._streams.error(
                                "TangoSource::getData() - "
                                "DataSource pool not set up",
                                std=False)

                        raise DataSourceSetupError(
                            "DataSource pool not set up")

                    self.__tngrp.getData(
                        self.__pool.counter, self.__proxy, self.member)
            except Exception:
                self.__connect()

                if self.group is None:
                    self.member.getData(self.__proxy)
                else:
                    if not hasattr(self.__tngrp, "getData"):
                        if self._streams:
                            self._streams.error(
                                "TangoSource::getData() - "
                                "DataSource pool not set up",
                                std=False)

                        raise DataSourceSetupError(
                            "DataSource pool not set up")

                    self.__tngrp.getData(
                        self.__pool.counter, self.__proxy, self.member)
            if hasattr(self.__tngrp, "lock"):
                self.__tngrp.lock.acquire()
            try:
                val = self.member.getValue(self.__decoders)
            finally:
                if hasattr(self.__tngrp, "lock"):
                    self.__tngrp.lock.release()
            return val

    def setDataSources(self, pool):
        """ sets the datasources

        :param pool: datasource pool
        :type pool: :class:`nxswriter.DataSourcePool.DataSourcePool`
        """

        self.__pool = pool
        pool.lock.acquire()
        try:
            if 'TANGO' not in self.__pool.common.keys():
                self.__pool.common['TANGO'] = {}
            if self.group:
                if self.group not in self.__pool.common['TANGO'].keys():
                    self.__pool.common['TANGO'][self.group] = TgGroup(
                        streams=self._streams)
                self.__tngrp = self.__pool.common['TANGO'][self.group]

                self.__tngrp.lock.acquire()
                tdv = self.__tngrp.getDevice(self.device)
                tdv.proxy = self.__proxy
                self.member = tdv.setMember(self.member)
        finally:
            if self.group:
                self.__tngrp.lock.release()
            pool.lock.release()


class TgGroup(object):

    """ Group of tango devices
    """

    def __init__(self, counter=0, streams=None):
        """ default constructor

        :param counter: counts of steps
        :type counter: :obj:`int`
        :param streams: tango-like steamset class
        :type streams: :class:`StreamSet` or :class:`tango.LatestDeviceImpl`
        """

        #: (:class:`threading.Lock`) threading lock
        self.lock = threading.Lock()
        #: (:obj:`int`) counter of steps
        self.counter = counter
        #: (:obj:`dict` <:obj:`str`,  :class:`TgDevice`> ) TANGO devices
        self.devices = {}
        #: (:class:`StreamSet` or :class:`tango.LatestDeviceImpl`) stream set
        self._streams = streams

    def getDevice(self, device):
        """ provides tango device

        :param device: tango device name
        :type device: :obj:`str`
        :returns: TgDevice instance of tango device
        :rtype: :class:`TgDevice`
        """

        if device not in self.devices:
            self.devices[device] = TgDevice(device, streams=self._streams)
        return self.devices[device]

    def __fetchAttributes(self, device):
        """ fetches attribute data for given device

        :param device: given device
        :type device: :class:`TgDevice`
        """

        attr = device.attributes
        alist = device.proxy.get_attribute_list()
        alist = [a.lower() for a in alist]

        errors = []
        for a in attr:
            ea = a
            if ea.lower() not in alist:
                errors.append((a, device.device))
        if errors:
            if self._streams:
                self._streams.error(
                    "TgGroup::getData() - "
                    "attribute not in tango "
                    "device attributes:%s" % errors,
                    std=False)

            raise DataSourceSetupError(
                "TgGroup::getData() - "
                "attribute not in tango "
                "device attributes:%s" % errors)

        res = device.proxy.read_attributes(attr)
        for i in range(len(attr)):
            mb = device.members[attr[i]]
            mb.setData(res[i])

    @classmethod
    def __fetchAttribute(cls, proxy, member):
        """ fetches attribute data for given proxy

        :param proxy: given proxy
        :type proxy: :class:`tango.DeviceProxy`
        :param member: given member
        :type member: :class:`TgMember`
        """

        alist = proxy.get_attribute_list()
        alist = [a.lower() for a in alist]
        if member.name.lower() in alist:
            emname = member.name
            da = proxy.read_attribute(emname)
            member.setData(da)

    @classmethod
    def __fetchProperty(cls, proxy, member):
        """ fetches property data for given member

        :param proxy: given proxy
        :type proxy: :class:`tango.DeviceProxy`
        :param member: given member
        :type member: :class:`TgMember`
        """

        plist = proxy.get_property_list('*')
        plist = [a.lower() for a in plist]
        emname = member.name
        if emname.lower() in plist:
            da = proxy.get_property(emname)[emname]
            member.setData(da)

    @classmethod
    def __fetchCommand(cls, proxy, member):
        """ fetches command data for given member

        :param proxy: given device proxy
        :type proxy: :class:`tango.DeviceProxy`
        :param member: given member
        :type member: :class:`TgMember`
        """

        clist = [cm.cmd_name
                 for cm in proxy.command_list_query()]
        clist = [a.lower() for a in clist]
        emname = member.name
        if emname.lower() in clist:
            cd = proxy.command_query(emname)
            da = proxy.command_inout(emname)
            member.setData(da, cd)

    def getData(self, counter, proxy=None, member=None):
        """ reads data from device proxy

        :param counter: counts of scan steps
        :type counter: :obj:`int`
        :param proxy: device proxy
        :type proxy: :class:`tango.DeviceProxy`
        :param member: required member
        :type member: :class:`TgMember`
        """

        with self.lock:
            if counter == self.counter:
                if proxy and member and not member.isDataSet():
                    if member.memberType == "attribute":
                        self.__fetchAttribute(proxy, member)
                    elif member.memberType == "command":
                        self.__fetchCommand(proxy, member)
                    elif member.memberType == "property":
                        self.__fetchProperty(proxy, member)
                return

            self.counter = counter

            for dv in self.devices.values():
                for mb in dv.members.values():
                    mb.reset()

                if not dv.proxy or not ProxyTools.isProxyValid(dv.proxy):
                    dv.proxy = ProxyTools.proxySetup(
                        dv.device, streams=self._streams)
                    if not dv.proxy:
                        if self._streams:
                            self._streams.error(
                                "TgGroup::getData() - "
                                "Setting up lasts to long: %s" % dv.device,
                                std=False)

                        raise DataSourceSetupError(
                            "TgGroup::getData() - "
                            "Setting up lasts to long: %s" % dv.device)

                if dv.attributes:
                    self.__fetchAttributes(dv)

                for mb in dv.members.values():
                    if mb.memberType == "property":
                        self.__fetchProperty(dv.proxy, mb)
                    elif mb.memberType == "command":
                        self.__fetchCommand(dv.proxy, mb)


class TgDevice(object):

    """ tango device
    """

    def __init__(self, device, proxy=None, streams=None):
        """ default constructor

        :param device: tango device name
        :type device: :obj:`str`
        :param proxy: device proxy
        :type proxy: :class:`tango.DeviceProxy`
        :param streams: tango-like steamset class
        :type streams: :class:`StreamSet` or :class:`tango.LatestDeviceImpl`
        """

        #: (:obj:`str`) tango device name
        self.device = device
        #: (:obj:`dict` <:obj:`str` , :class:`TgMember` > ) \
        #:      dictionary with tango members
        self.members = {}
        #: (:obj:`list` <:obj:`str`>) device attribute names
        self.attributes = []
        #: (:obj:`list` <:obj:`str`>) device property names
        self.properties = []
        #: (:obj:`list` <:obj:`str`>) device command names
        self.commands = []
        #: (:class:`tango.DeviceProxy`) device proxy
        self.proxy = proxy
        #: (:class:`StreamSet` or :class:`tango.LatestDeviceImpl`) stream set
        self._streams = streams

    def setMember(self, member):
        """ provides tango device member

        :param member: tango  device member
        :type member: :class:`TgMember`
        :returns: TgMember instance of tango device member
        :rtype: :class:`TgMember`
        """

        if member.name not in self.members:
            self.members[member.name] = member
            self.__setFlag(member)
        return self.members[member.name]

    def __setFlag(self, member):
        """ sets corresponding flag related to member type

        :param member: given tango device member
        :type member: :class:`TgMember`
        """
        emname = member.name
        if member.memberType == 'attribute':
            self.attributes.append(emname)
        elif member.memberType == 'property':
            self.properties.append(emname)
        elif member.memberType == 'command':
            self.commands.append(emname)


class TgMember(object):

    """ tango device member
    """

    def __init__(self, name, memberType='attribute', encoding=None,
                 streams=None):
        """ default constructor

        :param name: name of data record
        :type name: :obj:`str`
        :param memberType: member type of the data
        :type memberType: :obj:`str`
        :param encoding: encoding type of Tango DevEncoded variables
        :type encoding: :obj:`str`
        :param streams: tango-like steamset class
        :type streams: :class:`StreamSet` or :class:`tango.LatestDeviceImpl`
        """
        #: (:obj:`str`) name of data record
        self.name = name
        #: (:obj:`str`) member type of the data, i.e. attribute, property,...
        self.memberType = memberType
        #: (:obj:`str`) encoding type of Tango DevEncoded variables
        self.encoding = encoding
        #: {'rank': :obj:`str`, 'value': any, 'tangoDType': :obj:`str`, \
        #:        'shape': :obj:`list`<int>, 'encoding': :obj:`str`, \
        #:        'decoders': :obj:`str`} ) data value
        self.__value = None
        #: (:class:`tango.DeviceAttribute`) output data
        self.__da = None
        #: (:class:`tango.CommandInfo`) input command data
        self.__cd = None
        #: (:class:`StreamSet` or :class:`tango.LatestDeviceImpl`) stream set
        self._streams = streams

    def reset(self):
        """ cleans output value
        """
        self.__value = None
        self.__da = None
        self.__cd = None

    def setData(self, data, cmd=None):
        """ sets tango data

        :param data: output tango data
        :type data: :class:`tango.DeviceAttribute`
        :param cmd: input command data
        :type cmd: :class:`tango.CommandInfo`
        """

        self.__da = data
        self.__cd = cmd

    def isDataSet(self):
        """ checks if data is set

        :returns: True if data is set
        :rtype: :obj:`str`
        """
        status = True if self.__da else False
        if self.memberType == 'command':
            status = status and (True if self.__cd else False)
        return status

    def getValue(self, decoders=None):
        """ provides value of tango member

        :param decoders: decoder pool
        :type decoders: :class:`nxswriter.DecoderPool.DecoderPool`
        :returns: dictionary with {"rank":, "value":, "tangoDType":,
                  "shape":, "encoding":, "decoders":}
        :returns: dictionary with collected data
        :rtype: {'rank': :obj:`str`, 'value': any, 'tangoDType': :obj:`str`, \
        :        'shape': :obj:`list` <int>, 'encoding': :obj:`str`, \
        :        'decoders': :obj:`str`}
        """
        if self.__value:
            return self.__value
        if self.__da is None:
            if self._streams:
                self._streams.error(
                    "TgMember::getValue() - "
                    "Data for %s not fetched" % self.name,
                    std=False)

            raise DataSourceSetupError(
                "TgMember::getValue() -  "
                "Data of %s not fetched" % self.name)

        if self.memberType == "attribute":
            self.__value = {
                "rank": str(self.__da.data_format).split('.')[-1],
                "value": self.__da.value,
                "tangoDType": str(self.__da.type).split('.')[-1],
                "shape": ([self.__da.dim_y, self.__da.dim_x]
                          if self.__da.dim_y
                          else [self.__da.dim_x, 0]),
                "encoding": self.encoding, "decoders": decoders}
        elif self.memberType == "property":

            ntp = NTP()
            rank, shape, dtype = ntp.arrayRankShape(self.__da)

            if rank in NTP.rTf:
                if not shape or shape == [1] or shape == [1, 0]:
                    shape = [1, 0]
                    rank = 0
                    value = self.__da[0]
                else:
                    value = self.__da
                self.__value = {
                    "rank": NTP.rTf[rank], "value": value,
                    "tangoDType": NTP.pTt[dtype],
                    "shape": shape}
        elif self.memberType == "command":
            if self.__cd is None:
                if self._streams:
                    self._streams.error(
                        "TgMember::getValue() - "
                        "Data for %s not fetched" % self.name,
                        std=False)

                raise DataSourceSetupError(
                    "TgMember::getValue() -  "
                    "Data or %s not fetched" % self.name)
            self.__value = {
                "rank": "SCALAR",
                "value": self.__da,
                "tangoDType": str(self.__cd.out_type).split('.')[-1],
                "shape": [1, 0],
                "encoding": self.encoding,
                "decoders": decoders}
        return self.__value

    def getData(self, proxy):
        """ reads data from device proxy

        :param proxy: device proxy
        :type proxy: :class:`tango.DeviceProxy`
        """
        self.reset()
        ename = self.name
        if self.memberType == "attribute":
            alist = proxy.get_attribute_list()
            alist = [a.lower() for a in alist]
            if ename.lower() in alist:
                self.__da = proxy.read_attribute(ename)
        elif self.memberType == "property":
            plist = proxy.get_property_list('*')
            plist = [a.lower() for a in plist]
            if ename.lower() in plist:
                self.__da = proxy.get_property(
                    ename)[ename]
        elif self.memberType == "command":
            clist = [cm.cmd_name for cm in proxy.command_list_query()]
            clist = [a.lower() for a in clist]
            if ename.lower() in clist:
                self.__cd = proxy.command_query(ename)
                self.__da = proxy.command_inout(ename)
