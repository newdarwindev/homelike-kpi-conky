-- Shared Conky renderer. Only trusted, built-in metrics use conky_parse.
require 'cairo'
local use_back_buffer = os.getenv('CONKY_X11_BACK_BUFFER') == '1'
if use_back_buffer then require 'cairo_xlib' end
local state = os.getenv('XDG_STATE_HOME') or (os.getenv('HOME') .. '/.local/state')
local runtime = os.getenv('XDG_RUNTIME_DIR') or state
local paths = {kpi=state .. '/conky-kpi/panel.tsv',
               repos=runtime .. '/conky-repos.tsv', clock=runtime .. '/conky-clock.tsv'}
local sizes = {kpi={1896,270}, repos={1376,774}, clock={508,774}}
local bg, surface, track = '0e1725','131f30','26384b'
local ink, body, muted = 'f1f6fc','d5e0ed','a1b4ca'
local blue, green, gold, lilac = '75c9ff','61e2bd','ffca79','b7adff'
local families = {sans='Lato', mono='Liberation Mono', narrow='Liberation Sans Narrow'}
local colors = {}
local c, extents

local function color(hex)
    local rgb = colors[hex]
    if not rgb then
        rgb = {tonumber(hex:sub(1,2),16)/255, tonumber(hex:sub(3,4),16)/255,
               tonumber(hex:sub(5,6),16)/255, (tonumber(hex:sub(7,8),16) or 255)/255}
        colors[hex] = rgb
    end
    cairo_set_source_rgba(c, table.unpack(rgb))
end

local function rect(x,y,w,h,hex,r)
    color(hex)
    if not r or r <= 0 then
        cairo_rectangle(c,x,y,w,h)
    else
        local q = math.pi / 2
        r = math.min(w/2,h/2,r)
        cairo_new_sub_path(c)
        cairo_arc(c,x+w-r,y+r,r,-q,0)
        cairo_arc(c,x+w-r,y+h-r,r,0,q)
        cairo_arc(c,x+r,y+h-r,r,q,2*q)
        cairo_arc(c,x+r,y+r,r,2*q,3*q)
        cairo_close_path(c)
    end
    cairo_fill(c)
end

-- Cairo's default text API has no font fallback. Keep the common single
-- font path fast, but switch faces for multilingual subjects and job names.
local function fallback(cp,default)
    if cp >= 0x1f000 and cp <= 0x1faff then return 'Noto Color Emoji' end
    if cp >= 0x2e80 and cp <= 0xd7af or cp >= 0xf900 and cp <= 0xfaff then
        return 'Droid Sans Fallback'
    end
    if cp >= 0x590 and cp <= 0x10ff then return 'DejaVu Sans' end
    return default
end

local function text(x,y,label,size,hex,bold,width,align,font)
    color(hex)
    local face = families[font] or families.sans
    local weight = bold and CAIRO_FONT_WEIGHT_BOLD or CAIRO_FONT_WEIGHT_NORMAL
    cairo_select_font_face(c,face,CAIRO_FONT_SLANT_NORMAL,weight)
    cairo_set_font_size(c,size)
    local mixed = label:find('[\214-\225\227-\244]')
    local function measure(value,draw)
        if not mixed then
            cairo_text_extents(c,value,extents)
            return extents.x_advance
        end
        local from, last, advance = 1,nil,0
        local function run(stop)
            local fragment = value:sub(from,stop-1)
            cairo_select_font_face(c,last,CAIRO_FONT_SLANT_NORMAL,weight)
            cairo_text_extents(c,fragment,extents)
            advance = advance + extents.x_advance
            if draw then cairo_show_text(c,fragment) end
        end
        for pos,cp in utf8.codes(value) do
            local family = fallback(cp,face)
            if last and family~=last then run(pos); from = pos end
            last = family
        end
        if last then run(#value+1) end
        return advance
    end
    local span = measure(label)
    if width and width > 0 and span > width then
        -- Fit actual glyph advances. Never cut a multibyte character.
        local lo, hi = 0, utf8.len(label) or 0
        while lo < hi do
            local mid = (lo+hi+1)//2
            local prefix = label:sub(1,utf8.offset(label,mid+1)-1)
            if measure(prefix .. '…') <= width then lo = mid else hi = mid-1 end
        end
        label = label:sub(1,utf8.offset(label,lo+1)-1) .. '…'
        span = measure(label)
    end
    if align=='right' then x = x-span elseif align=='center' then x = x-span/2 end
    cairo_move_to(c,math.floor(x+0.5),math.floor(y+0.5))
    if mixed then measure(label,true) else cairo_show_text(c,label) end
end

local function command(row,now)
    local kind,hex,x,y,a,b,label = row:match('^([^\t]+)\t(%x+)\t([^\t]+)\t([^\t]+)\t([^\t]+)\t?([^\t]*)\t?(.*)$')
    if not kind then return end
    x,y,a = tonumber(x),tonumber(y),tonumber(a)
    if kind == 'rect' then
        rect(x,y,a,tonumber(b),hex,tonumber(label))
    elseif kind == 'dot' then
        color(hex)
        cairo_arc(c,x,y,a,0,2*math.pi)
        cairo_fill(c)
    elseif kind == 'line' then
        color(hex)
        cairo_set_line_width(c,tonumber(label) or 1.5)
        cairo_move_to(c,x,y)
        cairo_line_to(c,a,tonumber(b))
        cairo_stroke(c)
    elseif kind == 'age' then
        local stamp = tonumber(b)
        local minutes = math.max(0, math.floor((now-stamp)/60))
        if stamp == 0 then label = 'Waiting for GitHub'
        elseif minutes >= 12 then
            hex = gold
            label = 'Stale · ' .. minutes .. 'm ago'
        else label = label .. ' ' .. minutes .. 'm ago' end
        text(x,y,label,a,hex)
    elseif kind == 'text' then
        local bold,width,align,font = b:match('^(%d):([%d.]+):(%a+):(%a+)$')
        text(x,y,label,a,hex,bold=='1' or b=='1',tonumber(width),align,font)
    end
end

local function metric(expression)
    return conky_parse('${' .. expression .. '}'):match('^%s*(.-)%s*$')
end

local history = {{},{}}
local function system_graph(i,x,title,percent,detail,caption,accent)
    local data = history[i]
    data[#data+1] = percent
    if #data>230 then table.remove(data,1) end
    text(x,483,title,12,accent,true)
    text(x+232,483,detail,14,ink,true,172,'right')
    rect(x,492,232,4,track,2)
    rect(x,492,math.max(0,math.min(232,percent*2.32)),4,accent,2)
    for j,v in ipairs(data) do
        local h = math.max(1,math.min(29,0.29*v))
        rect(x+232-#data+j-1,530-h,1,h,accent .. 'a0')
    end
    rect(x,530,232,1,track)
    text(x,546,caption,12,muted,false,232)
end

local function clock()
    -- Keep both time zones and host vitals alive even when a collector is down.
    for i,zone in ipairs({'America/New_York','Asia/Tbilisi'}) do
        local x = i==1 and 18 or 272
        local accent = i==1 and blue or lilac
        local function tz(pattern) return metric('tztime ' .. zone .. ' ' .. pattern) end
        text(x,24,i==1 and 'NEW YORK' or 'TBILISI',12,accent,true)
        text(x+217,24,tz('%Z'),12,muted,true,90,'right')
        text(x-2,69,tz('%H:%M'),49,ink,true)
        text(x+147,68,tz('%S'),21,accent,true)
        text(x,91,tz('%A, %d %B %Y'),13,body,false,222)
    end
    rect(254,16,1,74,track)
    system_graph(1,16,'CPU',tonumber(metric('cpu cpu0')) or 0,metric('cpu cpu0') .. '%',
        'Load   ' .. metric('loadavg 1') .. '  /  ' .. metric('loadavg 2') .. '  /  ' .. metric('loadavg 3'),blue)
    system_graph(2,261,'MEMORY',tonumber(metric('memperc')) or 0,
        metric('mem') .. ' / ' .. metric('memmax'),metric('memavail') .. ' available   ·   ' .. metric('memperc') .. '% used',green)
    text(16,706,'Read   ' .. metric('diskio_read') .. '/s',12.5,blue,true,230)
    text(261,706,'Write   ' .. metric('diskio_write') .. '/s',12.5,lilac,true,230)
    text(16,737,metric('nodename'),14,ink,true,220)
    text(492,737,'Kernel   ' .. metric('kernel'),12,body,false,245,'right')
    text(492,758,'Up   ' .. metric('uptime_short'),12,body,false,215,'right')
end

function conky_dashboard(name)
    if not conky_window then return end
    local win = conky_window
    local s
    if use_back_buffer then
        -- XDBE on Conky 1.24.2. Only this compatibility surface is ours.
        s = cairo_xlib_surface_create(win.display,win.drawable,win.visual,win.width,win.height)
    else
        s = conky_surface()
    end
    if not s then return end
    local w,h = table.unpack(sizes[name])
    c = cairo_create(s)
    extents = cairo_text_extents_t:create()
    tolua.takeownership(extents)
    cairo_scale(c,conky_window.width / w,conky_window.height / h)
    rect(0,0,w,h,bg,13)
    -- Keep all bands inside the rounded outer silhouette.
    if name=='clock' then
        rect(0,716,w,58,surface,13)
        rect(0,716,w,13,surface)
    end
    local f = io.open(paths[name],'r')
    local now, stamp = os.time(),nil
    if f then
        for row in f:lines() do
            if row:sub(1,6)=='stamp\t' then stamp = tonumber(row:sub(7))
            else command(row,now) end
        end
        f:close()
    end
    if name=='clock' then clock() end
    if not f then
        local y = name=='clock' and 104 or 0
        rect(0,y,w,30,'483521')
        text(16,y+20,'Waiting for ' ..
            (name=='kpi' and 'KPI collector' or 'desktop collector'),14,gold,true)
    elseif name~='kpi' and (not stamp or now-stamp > 20) then
        local elapsed = stamp and now-stamp
        local age = 'Unknown age'
        if elapsed then
            age = (elapsed < 60 and tostring(math.floor(elapsed)) .. 's' or
                tostring(math.floor(elapsed/60)) .. 'm') .. ' since sample'
        end
        if name=='repos' then
            -- Replace the cached freshness label, keeping the column labels.
            rect(1152,9,211,51,'483521',7)
            text(1349,30,'Stale desktop data',14,gold,true,183,'right')
            text(1349,49,age,12,body,false,183,'right')
        else
            rect(0,104,w,30,'483521')
            text(16,124,'Stale desktop data   ·   ' .. age,14,gold,true,w-32)
        end
    end
    cairo_destroy(c)
    if use_back_buffer then cairo_surface_destroy(s) end
end
