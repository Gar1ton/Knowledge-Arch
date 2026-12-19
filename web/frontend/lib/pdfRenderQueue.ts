/**
 * PDF 页面渲染并发调度器：限制同时光栅化的页数，优先渲染离当前视口最近的页。
 *
 * 快速滚动长文档时，多个页面会同时进入可见缓冲区；不限并发会让所有页同时争抢
 * 单线程 pdf.js Worker，导致当前正在看的页面被屏外页拖慢。
 */

type Task = {
  id: number;
  priority: () => number;
  run: () => Promise<void>;
  cancelled: boolean;
};

export class PdfRenderQueue {
  private readonly maxConcurrent: number;
  private active = 0;
  private nextId = 1;
  private pending: Task[] = [];

  constructor(maxConcurrent = 2) {
    this.maxConcurrent = Math.max(1, maxConcurrent);
  }

  /** 提交一项渲染任务，返回取消函数（尚未启动时直接出队，避免无谓触发 pdf.js）。 */
  schedule(priority: () => number, run: () => Promise<void>): () => void {
    const task: Task = {
      id: this.nextId++,
      priority,
      run,
      cancelled: false,
    };
    this.pending.push(task);
    this.drain();
    return () => {
      task.cancelled = true;
      const idx = this.pending.indexOf(task);
      if (idx >= 0) this.pending.splice(idx, 1);
    };
  }

  private drain(): void {
    while (this.active < this.maxConcurrent && this.pending.length > 0) {
      let bestIndex = 0;
      let bestScore = this.pending[0].priority();
      for (let i = 1; i < this.pending.length; i++) {
        const score = this.pending[i].priority();
        if (score < bestScore) {
          bestScore = score;
          bestIndex = i;
        }
      }
      const [task] = this.pending.splice(bestIndex, 1);
      if (task.cancelled) continue;
      this.active += 1;
      void task
        .run()
        .catch(() => {
          // 错误已由页面组件自行处理，队列只负责释放并发槽位。
        })
        .finally(() => {
          this.active -= 1;
          this.drain();
        });
    }
  }
}
