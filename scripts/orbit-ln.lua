-- Load from the personal Lua plugins folder or with -X lua_script:scripts/orbit-ln.lua.
if _G.usrp_spectrum_orbit_ln_loaded then return end

local orbit = Proto("orbit_ln", "GE MDS Orbit LN")
local types = {
    [0] = "Access-point poll/status",
    [1] = "Addressed grant/control",
    [2] = "Remote transmit request",
    [3] = "Addressed poll/control",
    [4] = "Data",
}
local wrapper_types = {
    [0] = "Plain", [0x02] = "Aggregate", [0x04] = "AES-CCM", [0x05] = "AES-CCM with LZO",
    [0x06] = "AES-CCM aggregate", [0x25] = "LZO", [0x44] = "AES-CCM", [0x45] = "AES-CCM with LZO",
}
local management_messages = {
    [0] = "Connection request", [1] = "Connection response", [2] = "Connection abort", [3] = "IP information update",
    [4] = "Associated device update", [5] = "Device information update",
    [8] = "Reauthorization request", [9] = "Remote device information",
}
local crc = ProtoField.uint8("orbit_ln.crc", "MAC checksum byte", base.HEX)
local control = ProtoField.uint8("orbit_ln.control", "MAC control", base.HEX)
local kind = ProtoField.uint8("orbit_ln.type", "MAC type", base.DEC, types, 0x07)
local pending = ProtoField.bool("orbit_ln.pending", "Pending transaction", 8, nil, 0x08)
local special = ProtoField.bool("orbit_ln.special", "Special polling cycle", 8, nil, 0x10)
local poll_cycle = ProtoField.bool("orbit_ln.poll_cycle", "Poll cycle bit", 8, nil, 0x40)
local sequence = ProtoField.uint8("orbit_ln.sequence", "Sequence", base.DEC, nil, 0x38)
local retry = ProtoField.bool("orbit_ln.retry", "Retry", 8, nil, 0x40)
local address = ProtoField.uint16("orbit_ln.address", "Link address", base.HEX)
local source = ProtoField.uint16("orbit_ln.source", "Link source", base.HEX)
local next_hop = ProtoField.uint16("orbit_ln.next_hop", "Link next hop", base.HEX)
local direction = ProtoField.string("orbit_ln.direction", "Link direction")
local wrapper = ProtoField.uint8("orbit_ln.wrapper", "Host wrapper", base.HEX, wrapper_types)
local aggregate_count = ProtoField.uint8("orbit_ln.aggregate_count", "Aggregated packet count", base.DEC, nil, 0x7e)
local child_size = ProtoField.uint16("orbit_ln.child_size", "Child packet size", base.DEC)
local aggregate_child = ProtoField.bytes("orbit_ln.aggregate_child", "Aggregated packet")
local protection_status = ProtoField.uint8("orbit_ln.protection_status", "Protection status byte", base.HEX)
local counter = ProtoField.uint64("orbit_ln.counter", "Protected packet counter", base.DEC)
local ciphertext = ProtoField.bytes("orbit_ln.ciphertext", "AES-CCM ciphertext")
local tag = ProtoField.bytes("orbit_ln.ccm_tag", "AES-CCM authentication tag")
local eth_source = ProtoField.ether("orbit_ln.ethernet_source", "Ethernet source")
local eth_destination = ProtoField.ether("orbit_ln.ethernet_destination", "Ethernet destination")
local eth_length = ProtoField.uint16("orbit_ln.ethernet_length", "Ethernet payload length", base.DEC)
local management_version = ProtoField.uint8("orbit_ln.management_version", "Management protocol version", base.HEX)
local management_type = ProtoField.uint8("orbit_ln.management_type", "Management message", base.HEX, management_messages)
local network_name = ProtoField.string("orbit_ln.network_name", "Network name")
local management_link_id = ProtoField.uint16("orbit_ln.management_link_id", "Management link ID", base.HEX)
local primary_ipv4 = ProtoField.ipv4("orbit_ln.primary_ipv4", "Primary IPv4")
local security_caps = ProtoField.uint32("orbit_ln.security_capabilities", "Security capabilities", base.HEX)
local authentication = ProtoField.uint32("orbit_ln.authentication", "Device authentication", base.DEC,
    {[0] = "None", [1] = "PSK", [2] = "EAP"}, 0x000000ff)
local psk_mode = ProtoField.uint32("orbit_ln.psk_mode", "PSK mode", base.DEC,
    {[1] = "Static", [2] = "On-demand"}, 0x00000300)
local rohc_contexts = ProtoField.uint8("orbit_ln.rohc_contexts", "Advertised ROHC context pairs", base.DEC)
local ipv4_count = ProtoField.uint8("orbit_ln.ipv4_count", "Advertised IPv4 entry count", base.DEC)
local vlan = ProtoField.uint16("orbit_ln.ipv4_vlan", "VLAN for advertised IPv4", base.DEC)
local advertised_ipv4 = ProtoField.ipv4("orbit_ln.advertised_ipv4", "Advertised IPv4")
local time_reference = ProtoField.absolute_time("orbit_ln.time_reference", "AP time reference", base.UTC)
local time_offset = ProtoField.int32("orbit_ln.time_offset", "AP UTC offset in seconds", base.DEC)
local device_info_length = ProtoField.uint16("orbit_ln.device_info_length", "Device information length", base.DEC)
local device_info = ProtoField.bytes("orbit_ln.device_info", "Device information (Protobuf)")
local device_name = ProtoField.string("orbit_ln.device_name", "Remote device name")
local software_version = ProtoField.string("orbit_ln.software_version", "Remote software version")
local temperature = ProtoField.int32("orbit_ln.device_temperature", "Reported temperature", base.DEC)
local alarm = ProtoField.bool("orbit_ln.device_alarm", "Reported alarm active")
local rssi = ProtoField.int32("orbit_ln.device_rssi", "Reported RSSI", base.DEC)
local quality = ProtoField.uint32("orbit_ln.device_link_quality", "Reported link quality", base.DEC)
local snr = ProtoField.uint32("orbit_ln.device_snr", "Reported SNR", base.DEC)
local modulation = ProtoField.uint32("orbit_ln.device_modulation", "Reported modulation code", base.DEC)
orbit.fields = {crc, control, kind, pending, special, poll_cycle, sequence, retry, address, source, next_hop, direction, wrapper, counter,
    aggregate_count, child_size, aggregate_child, eth_source, eth_destination, eth_length, protection_status,
    ciphertext, tag, management_version, management_type, network_name, management_link_id,
    primary_ipv4, security_caps, authentication, psk_mode, rohc_contexts, ipv4_count, vlan, advertised_ipv4,
    time_reference, time_offset, device_info_length, device_info, device_name, software_version,
    temperature, alarm, rssi, quality, snr, modulation}

local discovery_address = string.char(0, 0xc0, 0x69, 0, 0xd1, 0x5c)
local mds_oui = string.char(0, 0x06, 0x3d)

local function read_varint(tvb, start, limit)
    local value = UInt64(0)
    for index = 0, math.min(9, limit - start - 1) do
        local byte = tvb(start + index, 1):uint()
        if index == 9 and byte > 1 then return end
        value = value + UInt64(byte % 128):lshift(index * 7)
        if byte < 128 then return value, start + index + 1 end
    end
end

local function add_device_info(tvb, packet, start, limit)
    local text_fields = {device_name, software_version}
    local numeric_fields = {[3] = temperature, [4] = alarm, [5] = rssi, [6] = quality, [7] = snr, [8] = modulation}
    local fields = {}
    while start < limit do
        local tag, value_start = read_varint(tvb, start, limit)
        if not tag or tag:higher() ~= 0 or tag:lower() < 8 then return end
        local field = math.floor(tag:lower() / 8)
        local wire = tag:lower() % 8
        if wire == 0 then
            local value, stop = read_varint(tvb, value_start, limit)
            if not value then return end
            if numeric_fields[field] then
                local number = value:lower()
                if (field == 3 or field == 5) and number >= 0x80000000 then
                    number = number - 0x100000000
                end
                if field == 4 then number = value:tonumber() ~= 0 end
                fields[field] = {numeric_fields[field], tvb(value_start, stop - value_start), number}
            end
            start = stop
        elseif wire == 1 or wire == 2 or wire == 5 then
            local size = wire == 1 and 8 or 4
            if wire == 2 then
                local prefix
                prefix, value_start = read_varint(tvb, value_start, limit)
                if not prefix or prefix:higher() ~= 0 then return end
                size = prefix:lower()
            end
            start = value_start + size
            if start > limit then return end
            if wire == 2 and text_fields[field] then
                local range = tvb(value_start, size)
                fields[field] = {text_fields[field], range, range:string(ENC_UTF_8)}
            end
        else
            return
        end
    end
    for field = 1, 8 do
        local item = fields[field]
        if item then packet:add(item[1], item[2], item[3]) end
    end
    return fields[1] and fields[1][3], fields[2] and fields[2][3]
end

local function management_name(tvb, start, length, link_address)
    if length < 52 or length > 1514 or tvb(start, 6):raw() ~= discovery_address or tvb(start + 6, 3):raw() ~= mds_oui
        or tvb(start + 12, 2):uint() ~= length - 14 or tvb(start + 16, 2):uint() ~= 0
        or (link_address and tvb(start + 50, 2):uint() ~= link_address) then
        return
    end
    local version = tvb(start + 14, 1):uint()
    local subtype = tvb(start + 15, 1):uint()
    if version ~= 12 and (version ~= 11 or (subtype ~= 0 and subtype ~= 4 and subtype ~= 5 and subtype ~= 9)) then
        return
    end
    local name = tvb(start + 18, 32):raw()
    local stop = name:find("%z")
    if not stop or stop == 1 or name:sub(1, stop - 1):find("[^ -~]") or name:sub(stop):find("[^%z]") then
        return
    end
    return name:sub(1, stop - 1)
end

local function add_management(tvb, packet, start, length, name)
    local header = packet:add(tvb(start, 14), "Orbit Ethernet header")
    header:add(eth_destination, tvb(start, 6))
    header:add(eth_source, tvb(start + 6, 6))
    header:add(eth_length, tvb(start + 12, 2))
    local subtype_field = tvb(start + 15, 1)
    local subtype = subtype_field:uint()
    local title = management_messages[subtype] or string.format("Management subtype 0x%02X", subtype)
    local summary = string.format('%s | network "%s"', title, name)
    packet = packet:add(tvb(start + 14, length - 14), title)
    packet:add(management_version, tvb(start + 14, 1))
    packet:add(management_type, subtype_field)
    packet:add(network_name, tvb(start + 18, #name))
    packet:add(management_link_id, tvb(start + 50, 2))
    if length >= 66 then
        packet:add_le(primary_ipv4, tvb(start + 54, 4))
        local security = tvb(start + 58, 4)
        local caps = packet:add_le(security_caps, security)
        caps:add_le(authentication, security)
        if security:le_uint() % 256 == 1 then
            caps:add_le(psk_mode, security)
        end
        packet:add(rohc_contexts, tvb(start + 62, 1))
    end
    if subtype == 9 then
        if length >= 68 then
            local length_field = tvb(start + 66, 2)
            local size = length_field:le_uint()
            if size > 0 and 68 + size <= length then
                packet:add_le(device_info_length, length_field)
                local body = packet:add(device_info, tvb(start + 68, size))
                local device, software = add_device_info(tvb, body, start + 68, start + 68 + size)
                if device then summary = summary .. " | " .. device end
                if software then summary = summary .. " | software " .. software end
            end
        end
        return summary
    end
    if length >= 67 then
        local count_field = tvb(start + 66, 1)
        local count = count_field:uint()
        if count <= 8 and 67 + 8 * count <= length then
            local tail = start + 67 + 8 * count
            local list = packet:add(tvb(start + 66, 1 + 8 * count), "Advertised IPv4 addresses")
            list:add(ipv4_count, count_field)
            local entries = {}
            for offset = start + 67, tail - 8, 8 do
                local vlan_field, ip_field = tvb(offset, 2), tvb(offset + 4, 4)
                local label = string.format("VLAN %d = %s", vlan_field:le_uint(), tostring(ip_field:le_ipv4()))
                local entry = list:add(tvb(offset, 8), label)
                entry:add_le(vlan, vlan_field)
                entry:add_le(advertised_ipv4, ip_field)
                if #entries < 3 then entries[#entries + 1] = label end
            end
            if count > #entries then entries[#entries + 1] = string.format("+%d more", count - #entries) end
            if #entries > 0 then summary = summary .. " | " .. table.concat(entries, ", ") end
            if subtype == 3 and tail + 15 <= start + length
                and tvb(tail, 1):uint() == 1 and tvb(tail + 1, 2):le_uint() == 12 then
                local seconds = tvb(tail + 3, 8)
                local epoch = seconds:le_int64():tonumber()
                if math.abs(epoch) <= 8640000000000 then
                    packet:add(time_reference, seconds, NSTime(epoch, 0))
                end
                packet:add_le(time_offset, tvb(tail + 11, 4))
            end
        end
    end
    return summary
end

local function add_protection(tvb, packet, start, length, transmitter, format, header_size)
    local crypto_start = start + header_size
    local ciphertext_length = length - header_size - 14
    if ciphertext_length < 0 then return end
    local wrapper_source = tvb(start, 2):uint()
    if wrapper_source ~= 0xfffe and wrapper_source ~= transmitter then return end
    local status = tvb(crypto_start, 1)
    if status:uint() ~= 0x20 and status:uint() ~= 0x80 then return end
    if format == 0x06 then
        packet:add(aggregate_count, tvb(start + 4, 1))
    end
    packet:add(protection_status, status)
    local value = tvb(crypto_start + 1, 5)
    local number = value:uint64()
    packet:add(counter, value, number)
    if ciphertext_length > 0 then
        packet:add(ciphertext, tvb(crypto_start + 6, ciphertext_length))
    end
    packet:add(tag, tvb(start + length - 8, 8))
    return string.format("%s | counter %s | %d ciphertext bytes", wrapper_types[format], tostring(number), ciphertext_length)
end

local function aggregate_option_count(tvb, start, length)
    if length < 6 or tvb(start + 3, 1):uint() ~= 1 or tvb(start + 5, 1):uint() ~= 0 then return end
    local options = tvb(start + 4, 1):uint()
    if options < 2 or options >= 128 or options % 2 ~= 0 then return end
    return options / 2
end

local function add_payload(tvb, packet, start, length, format, transmitter, link_address)
    if format == 0 then
        local ethernet_start, ethernet_length = start + 3, length - 3
        local name = management_name(tvb, ethernet_start, ethernet_length, link_address)
        if name then return add_management(tvb, packet, ethernet_start, ethernet_length, name) end
        if ethernet_length >= 14 and tvb(ethernet_start + 6, 3):raw() == mds_oui then
            local ethertype = tvb(ethernet_start + 12, 2):uint()
            if ethertype == 0x888e then return "EAPOL over Ethernet" end
            if ethertype >= 1536 then return string.format("Ethernet II | EtherType 0x%04X", ethertype) end
        end
        return string.format("Plain payload | %d bytes", ethernet_length)
    elseif format == 0x25 and length > 3 then
        return "LZO-compressed Ethernet"
    elseif format == 4 or format == 5 or format == 0x44 or format == 0x45 then
        local protected = add_protection(tvb, packet, start, length, transmitter, format, 3)
        if protected then return protected end
    elseif format == 0x06 then
        local count = aggregate_option_count(tvb, start, length)
        -- The length table is inside the encrypted body. Only the option count is visible.
        if count and length >= 20 + 5 * count then
            local protected = add_protection(tvb, packet, start, length, transmitter, format, 6)
            if protected then return string.format("%s | %d packets", protected, count) end
        end
    end
    return string.format("Host wrapper 0x%02X | %d bytes", format, length)
end

local function add_aggregate(tvb, packet, length, transmitter, link_address)
    local count = aggregate_option_count(tvb, 6, length - 6)
    if not count then return end
    local start = 12 + 2 * count
    if start > length then return end
    local lengths = {}
    local total = start
    for index = 1, count do
        local size = tvb(10 + index * 2, 2):le_uint()
        if size < 3 then return end
        lengths[index] = size
        total = total + size
    end
    if total ~= length then return end
    packet:add(aggregate_count, tvb(10, 1))
    local summaries = {}
    for index, size in ipairs(lengths) do
        local child = packet:add(aggregate_child, tvb(start, size))
        child:add_le(child_size, tvb(10 + index * 2, 2))
        local flags = tvb(start + 2, 1)
        child:add(wrapper, flags)
        local summary = add_payload(tvb, child, start, size, flags:uint(), transmitter, link_address)
        child:set_text(string.format("Aggregated packet %d | %s", index, summary))
        if index <= 2 then summaries[index] = summary end
        start = start + size
    end
    if count > #summaries then summaries[#summaries + 1] = string.format("+%d more", count - #summaries) end
    return string.format("Aggregate (%d) | %s", count, table.concat(summaries, " / "))
end

function orbit.dissector(tvb, pinfo, tree)
    local length = tvb:len()
    if length < 2 then return end
    local field = tvb(1, 1)
    local frame_type = field:uint() % 8
    pinfo.cols.protocol = "Orbit LN"
    pinfo.cols.info = types[frame_type] or ("MAC type " .. frame_type)
    local packet = tree:add(orbit, tvb())
    packet:add(crc, tvb(0, 1))
    packet:add(control, field)
    packet:add(kind, field)
    if frame_type == 0 and length == 2 then
        packet:add(pending, field)
        packet:add(special, field)
        packet:add(poll_cycle, field)
    elseif frame_type >= 1 and frame_type <= 3 and length == 4 then
        packet:add(address, tvb(2, 2))
    elseif frame_type == 4 and length >= 6 then
        packet:add(sequence, field)
        packet:add(retry, field)
        local transmitter = tvb(2, 2):uint()
        local link_address = tvb(4, 2):uint()
        packet:add(source, tvb(2, 2))
        packet:add(next_hop, tvb(4, 2))
        pinfo.cols.src = string.format("0x%04X", transmitter)
        pinfo.cols.dst = string.format("0x%04X", link_address)
        if transmitter == 0xfffe then
            packet:add(direction, "AP origin")
        elseif link_address == 0xfffe and transmitter ~= 0 and transmitter ~= 0xffff then
            packet:add(direction, "Remote to AP")
        end
        if length >= 9 then
            local wrapper_field = tvb(8, 1)
            packet:add(wrapper, wrapper_field)
            local format = wrapper_field:uint()
            if format == 2 then
                pinfo.cols.info = add_aggregate(tvb, packet, length, transmitter, link_address)
                    or "Aggregate | invalid length table"
            else
                pinfo.cols.info = add_payload(tvb, packet, 6, length - 6, format, transmitter, link_address)
            end
        end
    end
end

DissectorTable.get("wtap_encap"):add(wtap.USER0, orbit)

-- Recovered management Ethernet uses a length field and an Orbit header in place of LLC.
orbit:register_heuristic("eth", function(tvb, pinfo, tree)
    local length = tvb:len()
    local name = management_name(tvb, 0, length)
    if not name then return false end
    pinfo.cols.protocol = "Orbit Mgmt"
    pinfo.cols.info = add_management(tvb, tree:add(orbit, tvb()), 0, length, name)
    return true
end)

local phy = Proto("orbit_phy", "Orbit alternate-sync observation")
local phy_version = ProtoField.uint8("orbit_phy.version", "Observation format version", base.DEC)
local phy_frequency = ProtoField.uint64("orbit_phy.frequency_hz", "Frequency (Hz)", base.DEC)
local phy_duration = ProtoField.double("orbit_phy.duration_ms", "Duration (ms)")
local phy_pilots = ProtoField.uint16("orbit_phy.pilot_pairs", "Verified pilot pairs", base.DEC)
local phy_sync = ProtoField.double("orbit_phy.sync_agreement", "Sync agreement")
local phy_samples = ProtoField.bytes("orbit_phy.data_symbol_samples", "Pilot-corrected complex data symbols")
local phy_sample_count = ProtoField.uint32("orbit_phy.data_symbol_count", "Data symbol sample count", base.DEC)
local phy_unverified = ProtoField.uint16("orbit_phy.unverified_pilot_pair", "Unverified pilot position", base.DEC, nil, 0x7fff)
local phy_end_marker = ProtoField.bool("orbit_phy.end_marker", "Verified end marker", 16, nil, 0x8000)
phy.fields = {phy_version, phy_frequency, phy_duration, phy_pilots, phy_sync,
    phy_samples, phy_sample_count, phy_unverified, phy_end_marker}

function phy.dissector(tvb, pinfo, tree)
    local length = tvb:len()
    if length < 15 then return end
    local version = tvb(0, 1):uint()
    local duration = tvb(9, 2):le_uint() / 100
    local pilots = tvb(11, 2):le_uint()
    local start = 15
    local sample_count = (pilots - 1) * 16
    local unverified = 0
    if version == 3 then
        if length < 17 then return end
        local evidence = tvb(15, 2):le_uint()
        unverified = evidence % 0x8000
        if evidence == 0 or (unverified > 0 and (unverified < 4 or unverified >= pilots)) then return end
        start = 17
        if unverified > 0 then sample_count = pilots * 16 end
    end
    if not ((version == 1 and length == 15)
        or ((version == 2 or version == 3) and pilots >= 3 and length == start + sample_count * 8)) then return end
    pinfo.cols.protocol = "Orbit PHY"
    pinfo.cols.info = string.format("Alternate sync, %.2f ms, %d pilot pairs", duration, pilots)
    local observation = tree:add(phy, tvb())
    observation:add(phy_version, tvb(0, 1))
    observation:add_le(phy_frequency, tvb(1, 8))
    observation:add(phy_duration, tvb(9, 2), duration)
    observation:add_le(phy_pilots, tvb(11, 2))
    observation:add(phy_sync, tvb(13, 2), tvb(13, 2):le_uint() / 1000)
    if version == 3 then
        observation:add_le(phy_end_marker, tvb(15, 2))
        if unverified > 0 then observation:add_le(phy_unverified, tvb(15, 2)) end
    end
    if version >= 2 then
        observation:add(phy_sample_count, sample_count):set_generated()
        observation:add(phy_samples, tvb(start))
    end
end

DissectorTable.get("wtap_encap"):add(wtap.USER1, phy)
_G.usrp_spectrum_orbit_ln_loaded = true
