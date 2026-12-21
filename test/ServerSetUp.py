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
# \file ServerSetUp.py
# class with server settings
#
import os
import sys
import subprocess
import time

try:
    import tango
except Exception:
    import PyTango as tango


try:
    from TangoDbUtils import (
        add_device, add_server, database, delete_server)
except ImportError:
    from .TangoDbUtils import (
        add_device, add_server, database, delete_server)


# test fixture
class ServerSetUp(object):

    # constructor
    # \brief defines server parameters

    def __init__(self, device="testp09/testtdw/testr228", instance="TDWTEST"):
        # information about tango writer
        self.instance = instance
        self.device = device
        self.new_device_info_writer = tango.DbDevInfo()
        self.new_device_info_writer._class = "NXSDataWriter"
        self.new_device_info_writer.server = "NXSDataWriter/%s" % self.instance
        self.new_device_info_writer.name = device

        self._psub = None

    # test starter
    # \brief Common set up of Tango Server
    def setUp(self):
        print("tearing down ...")
        db = database()
        add_device(self.new_device_info_writer, db)
        add_server(
            self.new_device_info_writer.server, self.new_device_info_writer,
            db)

        if os.path.isfile("../NXSDataWriter"):
            self._psub = subprocess.call(
                "cd ..; python3 ./NXSDataWriter %s &" % self.instance,
                stdout=None,
                stderr=None, shell=True)
        else:
            self._psub = subprocess.call(
                "NXSDataWriter %s &" % self.instance, stdout=None,
                stderr=None, shell=True)
        sys.stdout.write("waiting for server ")

        found = False
        cnt = 0
        dvname = self.new_device_info_writer.name
        while not found and cnt < 1000:
            try:
                sys.stdout.write(".")
                sys.stdout.flush()
                exl = db.get_device_exported(dvname)
                if dvname not in exl.value_string:
                    time.sleep(0.01)
                    cnt += 1
                    continue
                dp = tango.DeviceProxy(dvname)
                time.sleep(0.01)
                if dp.state() == tango.DevState.ON:
                    found = True
            except Exception:
                found = False
            cnt += 1
        print("")
        if not found:
            raise RuntimeError(
                "NXSDataWriter %s (%s) is not running"
                % (self.instance, dvname))

    # test closer
    # \brief Common tear down oif Tango Server
    def tearDown(self):
        print("tearing down ...")
        delete_server(self.new_device_info_writer.server)

        with subprocess.Popen(
                "ps -efww | grep 'NXSDataWriter %s' | grep -v grep" %
                self.instance,
                stdout=subprocess.PIPE, shell=True) as proc:

            pipe = proc.stdout
            res = str(pipe.read(), "utf-8").split("\n")
            for r in res:
                sr = r.split()
                if len(sr) > 2:
                    subprocess.call(
                        "kill -9 %s" % sr[1], stderr=subprocess.PIPE,
                        shell=True)
            pipe.close()
