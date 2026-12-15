"""Public, explicitly enabled RouterOS 7 destination-list snapshots.

Only validated list names and IPv4 networks can enter executable exports.
The feed does not need router credentials or a registered router.
"""
import os
import re
import tempfile
import ipaddress
from destination_lists import annotated_comment
from pathlib import Path

NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
LIST = re.compile(r'[A-Za-z0-9_.:@+\-]{1,64}')
MAX_PREFIXES = 50000

def name(value):
    if not NAME.fullmatch(value):
        raise ValueError('Use letters, digits, underscore or hyphen for the file name')
    return value

def ros_string(value):
    """ASCII source, UTF-8 bytes in the RouterOS string, no script interpolation."""
    return '"' + ''.join(chr(b) if 32<=b<=126 and b not in (34,36,92) else '\\%02X'%b
                         for b in value.encode('utf-8')) + '"'

def render(feed, desired, provenance=None):
    # A single feed owns its own static records; other feeds, REST records and
    # manual/dynamic/disabled records are never removed.
    tag = 'EMS-FEED:' + name(feed)
    provenance=provenance or {}
    if not desired:
        raise ValueError('Empty feed')
    validated = {}
    for lst, prefixes in desired.items():
        if not LIST.fullmatch(lst) or not prefixes:
            raise ValueError('Invalid or empty Address List')
        nets = {ipaddress.IPv4Network(p, strict=True) for p in prefixes}
        if any(not p.is_global or p.prefixlen < 8 for p in nets):
            raise ValueError('Unexpected network')
        validated[lst] = sorted(nets)
    if sum(map(len, validated.values())) > MAX_PREFIXES:
        raise ValueError('Too many prefixes')
    # RouterOS compares IPv4 hosts without /32. Keep canonical host notation.
    def address(p):
        return str(p.network_address) if p.prefixlen == 32 else str(p)
    # Use an independent dictionary of wanted prefixes and add all entries
    # before stale cleanup. Do not delete anything if any add fails.
    lines = ['# EMS Route Manager / RouterOS 7',
             '# Import only from a trusted server on an isolated network or HTTPS.',
             '{',
             '  :local wanted [:toarray ""]',
             '  :local notes [:toarray ""]',
             '  :local ownerTag '+ros_string(tag),
             '  :local ownerPrefix '+ros_string(tag+' | ')]
    for lst, nets in sorted(validated.items()):
        for net in nets:
            ip = address(net)
            key = lst + '|' + ip
            note=annotated_comment(tag,provenance.get((lst,str(net)),()))
            quoted=ros_string(note)
            if note!=tag:
                lines.append(f'  :set ($notes->"{key}") {quoted}')
            lines += [
                f'  :set ($wanted->"{key}") true',
                f'  :if ([:len [/ip firewall address-list find where list="{lst}" and address="{ip}" and dynamic=no and disabled=no]] = 0) do={{',
                f'    /ip firewall address-list add list="{lst}" address="{ip}" comment={quoted}',
                '  }',
            ]
    for lst, nets in sorted(validated.items()):
        lines += [
            f'  :foreach id in=[/ip firewall address-list find where list="{lst}" and dynamic=no and disabled=no] do={{',
            '    :local ip [/ip firewall address-list get $id address]',
            f'    :local key ("{lst}|" . $ip)',
            '    :local oldNote [/ip firewall address-list get $id comment]',
            '    :if (($oldNote = $ownerTag) || ([:pick $oldNote 0 [:len $ownerPrefix]] = $ownerPrefix)) do={',
            '      :if (($wanted->$key) != true) do={ /ip firewall address-list remove $id } else={',
            '        :local newNote ($notes->$key)',
            '        :if (([:typeof $newNote] = "str") && ($oldNote != $newNote)) do={ /ip firewall address-list set $id comment=$newNote }',
            '      }',
            '    }',
            '  }',
        ]
    lines += ['}', '']
    return '\n'.join(lines).encode('ascii')

def publish(directory, feed, data):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / (name(feed)+'.rsc')
    fd, tmp = tempfile.mkstemp(dir=directory, prefix='.snapshot-')
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp,target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return target
