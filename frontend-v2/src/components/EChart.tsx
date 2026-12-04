import { useEffect, useRef } from 'react';
import * as echarts from 'echarts';

interface EChartProps {
  option: echarts.EChartsCoreOption;
  className?: string;
  height?: number | string;
  onClickPoint?: (params: unknown) => void;
}

export function EChart({ option, className = '', height = 300, onClickPoint }: EChartProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const instance = echarts.init(el);
    chartRef.current = instance;

    const ro = new ResizeObserver(() => {
      instance.resize();
    });
    ro.observe(el);

    return () => {
      ro.disconnect();
      instance.dispose();
      chartRef.current = null;
    };
  }, []);

  useEffect(() => {
    const inst = chartRef.current;
    if (!inst) return;
    inst.setOption(option, { notMerge: true });
  }, [option]);

  useEffect(() => {
    const inst = chartRef.current;
    if (!inst || !onClickPoint) return;
    const handler = (params: unknown) => onClickPoint(params);
    inst.on('click', handler);
    return () => {
      inst.off('click', handler);
    };
  }, [onClickPoint]);

  return (
    <div
      ref={containerRef}
      className={className}
      style={{ width: '100%', height: typeof height === 'number' ? `${height}px` : height }}
    />
  );
}
