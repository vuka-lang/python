```vuka-html
<!-- pages/index.vuka.html -->
<script lang="python">
import vuka


@vuka.live()
class Counter(vuka.Live):
    count: int = 0
    step: vuka.Url[int] = 5

    def add(self, n: int):
        self.count += n

    def reset(self):
        self.count = 0
</script>

<main class="counter">
  <p class="count">{count}</p>
  <button onClick={add(1)}>+1</button>
  <button onClick={add(step)}>+{step}</button>
  <button onClick={reset}>reset</button>
</main>
```
