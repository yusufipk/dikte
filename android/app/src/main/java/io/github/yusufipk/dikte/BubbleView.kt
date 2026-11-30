package io.github.yusufipk.dikte

import android.animation.ValueAnimator
import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.view.View
import android.view.animation.LinearInterpolator
import androidx.core.content.ContextCompat

enum class BubbleState { IDLE, RECORDING, WORKING, DONE, ERROR }

/**
 * The floating button. Drawn by hand rather than with Compose: a window that
 * belongs to a service has no lifecycle owner for Compose to hang on, and a
 * circle with an icon does not need one.
 */
class BubbleView(context: Context) : View(context) {
    private val density = resources.displayMetrics.density
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val ring = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 3 * density
        strokeCap = Paint.Cap.ROUND
    }
    private val arc = RectF()
    private var level = 0f
    private var spin = 0f
    private val spinner = ValueAnimator.ofFloat(0f, 360f).apply {
        duration = 900
        repeatCount = ValueAnimator.INFINITE
        interpolator = LinearInterpolator()
        addUpdateListener { spin = it.animatedValue as Float; invalidate() }
    }

    var state = BubbleState.IDLE
        set(value) {
            field = value
            if (value == BubbleState.WORKING) spinner.start() else spinner.cancel()
            if (value != BubbleState.RECORDING) level = 0f
            contentDescription = context.getString(when (value) {
                BubbleState.RECORDING -> R.string.bubble_stop
                BubbleState.WORKING -> R.string.bubble_working
                else -> R.string.bubble_start
            })
            invalidate()
        }

    init {
        state = BubbleState.IDLE
    }

    fun setLevel(value: Float) {
        // Eased so the ring breathes with the voice rather than flickering.
        level = level * 0.6f + value * 0.4f
        invalidate()
    }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) {
        val size = (64 * density).toInt()
        setMeasuredDimension(size, size)
    }

    override fun onDraw(canvas: Canvas) {
        val cx = width / 2f
        val cy = height / 2f
        val pad = 6 * density
        val radius = cx - pad
        fill.color = color(when (state) {
            BubbleState.IDLE, BubbleState.WORKING -> R.color.bubble_idle
            BubbleState.RECORDING -> R.color.bubble_recording
            BubbleState.DONE -> R.color.bubble_done
            BubbleState.ERROR -> R.color.bubble_error
        })
        fill.setShadowLayer(4 * density, 0f, 1.5f * density, 0x66000000)
        canvas.drawCircle(cx, cy, radius, fill)

        // The idle disc is near black, so a light rim keeps it findable over
        // a dark app; the disc itself carries it over a light one.
        val inner = radius - ring.strokeWidth / 2
        when (state) {
            BubbleState.IDLE -> {
                ring.color = color(R.color.bubble_ring)
                ring.alpha = 255
                canvas.drawCircle(cx, cy, inner, ring)
            }
            BubbleState.WORKING -> {
                ring.color = color(R.color.bubble_track)
                ring.alpha = 255
                canvas.drawCircle(cx, cy, inner, ring)
                ring.color = color(R.color.bubble_ring)
                arc.set(cx - inner, cy - inner, cx + inner, cy + inner)
                canvas.drawArc(arc, spin, 100f, false, ring)
            }
            BubbleState.RECORDING -> {
                // The voice level as a ring just outside the button.
                ring.color = color(R.color.bubble_recording)
                ring.alpha = (90 + 165 * level).toInt()
                canvas.drawCircle(cx, cy, radius + 1.5f * density + level * 3 * density, ring)
            }
            else -> Unit
        }

        val icon = ContextCompat.getDrawable(context, when (state) {
            BubbleState.RECORDING -> R.drawable.ic_stop
            BubbleState.DONE -> R.drawable.ic_check
            BubbleState.ERROR -> R.drawable.ic_error
            else -> R.drawable.ic_mic
        })?.mutate() ?: return
        // The amber error disc is light, so its mark is drawn dark.
        icon.setTint(color(if (state == BubbleState.ERROR) R.color.dikte_base else R.color.dikte_text))
        val half = (12 * density).toInt()
        icon.setBounds(cx.toInt() - half, cy.toInt() - half, cx.toInt() + half, cy.toInt() + half)
        icon.draw(canvas)
    }

    override fun onDetachedFromWindow() {
        spinner.cancel()
        super.onDetachedFromWindow()
    }

    private fun color(id: Int) = ContextCompat.getColor(context, id)
}
