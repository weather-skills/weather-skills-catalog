// Wind roses from a wind-rose-counts table: for each direction sector, one stacked bar per
// speed class, its length the percent of all samples (calms are in calm_frequency, not drawn).
// A table with one more dim (wind-rose-counts --by hour_group, or --keep station_id) gets one
// rose per entry of it, four to a row, titled by its label; pick out any further dim first.
// plot.py -i station_rose.zarr=WR --spec windrose.jsonnet -o windrose.png
local inputs = std.extVar('inputs');
local wr = inputs.WR;
local extra = [d for d in std.objectFields(wr.dims) if d != 'direction' && d != 'speed_bin'];
local panels = if extra == [] then 1 else wr.dims[extra[0]];
local cols = std.min(panels, 4);
local rows = std.ceil(panels / cols);
local edges = wr.coords.speed_bin;
local n = std.length(edges);
local palette = ['#ffffcc', '#c7e9b4', '#7fcdbb', '#41b6c4', '#1d91c0', '#225ea8', '#0c2c84'];
// Fewer classes than colours take the darkest ones, so a single class stays visible.
local color(i) = if n <= std.length(palette) then palette[std.length(palette) - n + i]
                 else palette[std.floor(i * (std.length(palette) - 1) / (n - 1))];
local label(i) = if i < n - 1 then '%g–%g' % [edges[i], edges[i + 1]] else '≥ %g' % edges[i];
local pick(k) = if extra == [] then '' else '.isel(%s=%d)' % [extra[0], k];
local polar(k) = 'polar' + (if k == 0 then '' else std.toString(k + 1));
local gap = 0.04;
{
  data: [
    {
      type: 'barpolar', subplot: polar(k), name: label(i), legendgroup: label(i), showlegend: k == 0,
      marker: { color: color(i), line: { color: 'white', width: 0.5 } },
      r: '@WR.frequency%s.isel(speed_bin=%d)' % [pick(k), i], theta: '@WR.direction',
    }
    for k in std.range(0, panels - 1)
    for i in std.range(0, n - 1)
  ],
  layout: {
    width: std.max(260 * cols + 160, 620), height: std.max(300 * rows + 80, 520),
    title: { text: 'Wind roses: percent of samples by direction the wind blows from' },
    legend: { title: { text: '@WR.speed_bin.attrs.units' } },
    annotations: [
      {
        text: std.toString(wr.coords[extra[0]][k]), showarrow: false, xref: 'paper', yref: 'paper',
        x: (k % cols + 0.5) / cols, y: 1 - std.floor(k / cols) / rows - 2 * gap, yanchor: 'bottom',
      }
      for k in std.range(0, if extra == [] then -1 else panels - 1)
    ],
  } + {
    [polar(k)]: {
      domain: {
        x: [(k % cols) / cols + gap, (k % cols + 1) / cols - gap],
        y: [1 - (std.floor(k / cols) + 1) / rows + gap, 1 - std.floor(k / cols) / rows - 4 * gap],
      },
      angularaxis: { rotation: 90, direction: 'clockwise', tickvals: [0, 90, 180, 270], ticktext: ['N', 'E', 'S', 'W'] },
      radialaxis: { ticksuffix: '%', nticks: 4, angle: 45, tickangle: 45, tickfont: { size: 9 } },
    }
    for k in std.range(0, panels - 1)
  },
}
