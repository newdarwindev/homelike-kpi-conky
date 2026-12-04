require 'cairo'

local state = os.getenv('XDG_STATE_HOME') or (os.getenv('HOME') .. '/.local/state')
local path = state .. '/conky-kpi/panel.tsv'

local function color(context, hex)
    local rgb = tonumber(string.sub(hex, 1, 6), 16)
    local alpha = #hex >= 8 and tonumber(string.sub(hex, 7, 8), 16) / 255 or 1
    cairo_set_source_rgba(context, (rgb >> 16) / 255, ((rgb >> 8) & 255) / 255, (rgb & 255) / 255, alpha)
end

function conky_kpi()
    local window = conky_window
    if not window then return end
    local file = io.open(path, 'r')
    if not file then return end
    local surface = conky_surface()
    if not surface then
        file:close()
        return
    end
    local context = cairo_create(surface)
    for row in file:lines() do
        local kind, hex, x, y, a, b, label =
            row:match('^([^\t]+)\t(%x+)\t([^\t]+)\t([^\t]+)\t([^\t]+)\t?([^\t]*)\t?(.*)$')
        if kind then
            x, y, a = tonumber(x), tonumber(y), tonumber(a)
            color(context, hex)
            if kind == 'rect' then
                cairo_rectangle(context, x, y, a, tonumber(b))
                cairo_fill(context)
            elseif kind == 'dot' then
                cairo_arc(context, x, y, a, 0, 2 * math.pi)
                cairo_fill(context)
            elseif kind == 'line' then
                cairo_set_line_width(context, 1.5)
                cairo_move_to(context, x, y)
                cairo_line_to(context, a, tonumber(b))
                cairo_stroke(context)
            elseif kind == 'text' or kind == 'age' then
                if kind == 'age' then
                    local stamp = tonumber(b)
                    local minutes = math.max(0, math.floor((os.time() - stamp) / 60))
                    if stamp == 0 then
                        label = 'Waiting for GitHub'
                    elseif minutes >= 12 then
                        color(context, 'ffc857')
                        label = 'Stale · ' .. minutes .. 'm ago'
                    else
                        label = label .. ' ' .. minutes .. 'm ago'
                    end
                end
                cairo_select_font_face(context, 'Liberation Sans Narrow', y <= 18 and CAIRO_FONT_SLANT_ITALIC or CAIRO_FONT_SLANT_NORMAL,
                    b == '1' and CAIRO_FONT_WEIGHT_BOLD or CAIRO_FONT_WEIGHT_NORMAL)
                cairo_set_font_size(context, a)
                cairo_move_to(context, x, y)
                cairo_show_text(context, label)
            end
        end
    end
    file:close()
    cairo_destroy(context)
end
