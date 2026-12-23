// SPDX-License-Identifier: GPL-2.0
/*
 * BMI088 on I2C, with the accelerometer chip select (CSB1) shared with an SPI display.
 *
 * The RDK IMU module wires CSB1 to header pin 24, which is also the chip select of 3.5" SPI
 * displays. The accelerometer powers up in I2C mode and switches to SPI on a rising edge of CSB1
 * (datasheet rev. 1.9, chapters 3 and 6), so every display update takes it off the I2C bus. While
 * the display is selected, the accelerometer would also decode I2C traffic as SPI and could drive
 * SDO1, which is strapped to VDDIO in I2C mode. This driver therefore
 *
 *  - keeps the I2C bus locked for as long as the SPI controller has a device selected, and
 *  - once the display is idle, sends the accelerometer a soft reset in SPI framing, bit-banged on
 *    SCL, SDA and CSB1. That returns it to I2C mode in about 2 ms, without a power cycle.
 *
 * CSB1 does not affect the gyroscope; its FIFO bridges the time the I2C bus is locked.
 *
 * Both chips also mishandle samples that coincide with an address on the I2C bus, so transfers to
 * them and to the other devices on that bus are kept clear of the data ready interrupts.
 */
#include <linux/delay.h>
#include <linux/gpio.h>
#include <linux/i2c.h>
#include <linux/iio/buffer.h>
#include <linux/iio/iio.h>
#include <linux/iio/kfifo_buf.h>
#include <linux/iio/sysfs.h>
#include <linux/interrupt.h>
#include <linux/kthread.h>
#include <linux/module.h>
#include <linux/of.h>
#include <linux/of_gpio.h>
#include <linux/rcupdate.h>
#include <linux/spi/spi.h>

#define BMI_CHIP_ID		0x00

#define ACC_ID			0x1e
#define ACC_DATA		0x12
#define ACC_TEMP		0x22
#define ACC_CONF		0x40
#define ACC_CONF_400HZ		0xaa	/* normal filter */
#define ACC_RANGE		0x41
#define ACC_INT1_IO		0x53
#define ACC_INT1_PUSH_PULL_HIGH	0x0a
#define ACC_INT_MAP		0x58
#define ACC_INT1_DRDY		0x04
#define ACC_PWR_CONF		0x7c
#define ACC_PWR_CTRL		0x7d
#define ACC_PWR_ON		0x04
#define ACC_SOFTRESET		0x7e

#define GYR_ID			0x0f
#define GYR_FIFO_STATUS		0x0e
#define GYR_FIFO_OVERRUN	0x80
#define GYR_RANGE		0x0f
#define GYR_BANDWIDTH		0x10
#define GYR_BW_400HZ		0x03
#define GYR_LPM1		0x11
#define GYR_INT_CTRL		0x15
#define GYR_INT_DRDY		0x80
#define GYR_INT_IO		0x16
#define GYR_INT3_PUSH_PULL_HIGH	0x0d
#define GYR_INT_MAP		0x18
#define GYR_INT3_DRDY		0x01
#define GYR_FIFO_CONFIG_1	0x3e
#define GYR_FIFO_STREAM		0x80
#define GYR_FIFO_DATA		0x3f

#define SOFTRESET_CMD		0xb6
#define RATE_HZ			400
#define PERIOD_US		(USEC_PER_SEC / RATE_HZ)
#define GUARD_US		60	/* uncertainty of the time of the next sample */
#define GYR_FIFO_DEPTH		100
#define GYR_BURST		20	/* frames per I2C transfer */
#define GYR_BACKLOG		60	/* frames that must be read before anything else */
#define STAMPS			128	/* power of two, more than GYR_FIFO_DEPTH */
#define SETTLE			1	/* first accelerometer samples to drop */

#define CS_QUIET_US		500	/* shorter pauses are part of one display update */
#define STARVE_MS		150	/* without acceleration before the display has to wait */
#define STARVE_WAIT_MS		30	/* how long it then waits at most */

enum { ACC, GYR };
enum { EV_ACC, EV_CS };
enum { PIN_SCL, PIN_SDA, PIN_CSB1, PIN_INT1, PIN_INT3, PINS };

static const char * const pin_names[PINS] = {
	"scl-gpios", "sda-gpios", "csb1-gpios", "int1-gpios", "int3-gpios"
};

struct bmi_sensor {
	struct bmi088 *b;
	struct i2c_client *client;
	int range;
	ktime_t irq_at;			/* latest data ready interrupt */
	int period_us;			/* measured; the chips' clocks are a few percent off */
	s16 last[3];
	atomic_t samples;
	struct {
		__le16 ch[3];
		s64 ts __aligned(8);
	} scan;
};

struct bmi088 {
	struct device *dev;
	struct i2c_adapter *adap;
	const struct i2c_lock_operations *bus_ops;
	struct iio_dev *iio[2];
	struct mutex lock;		/* users */
	int users;
	bool running;
	int pin[PINS];

	struct task_struct *task;
	wait_queue_head_t wq;		/* work for the thread */
	wait_queue_head_t fresh;	/* a sample was stored */
	unsigned long events;

	/* sharing CSB1; written by the SPI core's transfer context */
	struct spi_device *display;
	void (*set_cs)(struct spi_device *spi, bool level);
	bool selected;
	ktime_t cs_released;
	ktime_t held_back;

	bool acc_alive;			/* in I2C mode and configured */
	int acc_settle;
	int acc_fails;
	ktime_t acc_seen;
	s64 acc_stamp;
	s16 temp;
	unsigned long temp_next;
	atomic_t recoveries;

	s64 stamp[STAMPS];		/* time of each gyroscope data ready interrupt */
	unsigned int stamp_head;
	unsigned int gyr_done;		/* samples read, same numbering */
	int read_us;			/* how long it takes to read one register */
	atomic_t gyr_lost;
	unsigned int watermark;
	__le16 frames[GYR_BURST][3];
};

/* spi_controller::set_cs has no context argument, and a board has one CSB1 */
static struct bmi088 *shared;

/* Only for loading without a device tree node */
static char *display;
module_param(display, charp, 0444);
MODULE_PARM_DESC(display, "SPI device sharing CSB1, e.g. spi1.1");
static int pins[PINS] = { -1, -1, -1, -1, -1 };
module_param_array(pins, int, NULL, 0444);
MODULE_PARM_DESC(pins, "GPIO numbers of SCL,SDA,CSB1,INT1,INT3");

static struct bmi_sensor *sensor(struct bmi088 *b, int which)
{
	return iio_priv(b->iio[which]);
}

/* ---------------------------------------------------------------- registers */

static int bmi_next_us(struct bmi_sensor *s)
{
	return READ_ONCE(s->period_us) -
	       (int)clamp_t(s64, ktime_us_delta(ktime_get(), READ_ONCE(s->irq_at)), 0, INT_MAX / 2);
}

/*
 * Both chips mishandle a new sample if an address, even that of the other chip, is on the I2C bus
 * at that moment: the accelerometer keeps the old data, and the gyroscope's FIFO loses count. So
 * before a transfer, let a sample pass that is due within the next "us" microseconds.
 */
static void bmi_wait_gap(struct bmi088 *b, int us)
{
	int tries, i, next, wait;

	for (tries = 0; tries < 4; tries++) {
		wait = 0;
		for (i = ACC; i <= GYR; i++) {
			if (i == ACC && !READ_ONCE(b->acc_alive))
				continue;
			next = bmi_next_us(sensor(b, i));
			if (next > -GUARD_US && next < us + GUARD_US)
				wait = max(wait, next + GUARD_US);
		}
		if (!wait)
			return;
		usleep_range(wait, wait + 20);
	}
}

/* Transfers; the caller holds the I2C bus. */
static int bmi_xfer(struct bmi088 *b, struct i2c_msg *msg, int num)
{
	int ret;

	bmi_wait_gap(b, b->read_us);
	ret = __i2c_transfer(b->adap, msg, num);
	return ret == num ? 0 : ret < 0 ? ret : -EIO;
}

static int bmi_read(struct bmi088 *b, int which, u8 reg, void *buf, int len)
{
	u16 addr = sensor(b, which)->client->addr;
	struct i2c_msg msg[2] = {
		{ .addr = addr, .len = 1, .buf = &reg },
		{ .addr = addr, .flags = I2C_M_RD, .len = len, .buf = buf },
	};

	return bmi_xfer(b, msg, 2);
}

static int bmi_write(struct bmi088 *b, int which, u8 reg, u8 val)
{
	u8 buf[2] = { reg, val };
	struct i2c_msg msg = { .addr = sensor(b, which)->client->addr, .len = 2, .buf = buf };

	return bmi_xfer(b, &msg, 1);
}

/* The adapter's own lock: this driver looks for the gaps itself, before each transfer. */
static void bmi_lock_bus(struct bmi088 *b)
{
	b->bus_ops->lock_bus(b->adap, I2C_LOCK_ROOT_ADAPTER);
}

static void bmi_unlock_bus(struct bmi088 *b)
{
	b->bus_ops->unlock_bus(b->adap, I2C_LOCK_ROOT_ADAPTER);
}

/*
 * Other devices on the bus, such as the touch controller of the display, put addresses on it too.
 * Let them wait for a gap as well: they take the bus through the adapter's lock operations, which
 * have no context argument, so this is for the first BMI088 only. The addresses are in the first
 * bytes of a transfer, which take no longer than reading one register.
 */
static struct bmi088 *guard;
static struct i2c_lock_operations guard_ops;
static atomic_t guard_users = ATOMIC_INIT(0);

static void bmi_guard_lock_bus(struct i2c_adapter *adap, unsigned int flags)
{
	struct bmi088 *b;

	atomic_inc(&guard_users);
	b = guard;
	b->bus_ops->lock_bus(adap, flags);
	bmi_wait_gap(b, READ_ONCE(b->read_us));
	atomic_dec(&guard_users);
}

static void bmi_unguard(void *data)
{
	struct bmi088 *b = data;

	WRITE_ONCE(b->adap->lock_ops, b->bus_ops);
	/* a task may be about to enter the function above, be asleep in it, or be about to leave */
	synchronize_rcu_tasks();
	while (atomic_read(&guard_users))
		msleep(20);
	synchronize_rcu_tasks();
	guard = NULL;
}

static int bmi_guard(struct bmi088 *b)
{
	if (guard)
		return 0;
	guard = b;
	guard_ops = *b->bus_ops;
	guard_ops.lock_bus = bmi_guard_lock_bus;
	/* both use the same lock, so it does not matter if the bus is locked right now */
	smp_store_release(&b->adap->lock_ops, &guard_ops);
	return devm_add_action_or_reset(b->dev, bmi_unguard, b);
}

/* ---------------------------------------------------------------- sharing CSB1 */

/* The SPI core calls this around every transfer, in process context. */
static void bmi_set_cs(struct spi_device *spi, bool level)
{
	struct bmi088 *b = shared;
	bool select = level == !!(spi->mode & SPI_CS_HIGH);
	ktime_t now = ktime_get();

	if (select && !b->selected) {
		/* back-to-back display updates: let one acceleration sample in now and then */
		if (READ_ONCE(b->running) && !READ_ONCE(b->acc_fails) &&
		    ktime_ms_delta(now, READ_ONCE(b->acc_seen)) > STARVE_MS &&
		    ktime_ms_delta(now, b->held_back) > STARVE_MS) {
			b->held_back = now;
			wait_event_hrtimeout(b->fresh, ktime_after(READ_ONCE(b->acc_seen), now),
					     ms_to_ktime(STARVE_WAIT_MS));
		}
		bmi_lock_bus(b);
		b->selected = true;
		if (spi_get_chipselect(spi, 0) == spi_get_chipselect(b->display, 0))
			WRITE_ONCE(b->acc_alive, false);
	}

	b->set_cs(spi, level);

	if (!select && b->selected) {
		b->cs_released = ktime_get();
		b->selected = false;
		bmi_unlock_bus(b);
		set_bit(EV_CS, &b->events);
		wake_up(&b->wq);
	}
}

static void bmi_unshare(void *data)
{
	struct bmi088 *b = data;
	struct spi_controller *ctlr = b->display->controller;

	spi_bus_lock(ctlr);
	ctlr->set_cs = b->set_cs;
	shared = NULL;
	spi_bus_unlock(ctlr);
	put_device(&b->display->dev);
}

static int bmi_match_display(struct device *dev, const void *data)
{
	const struct of_phandle_args *args = data;
	struct spi_device *spi = to_spi_device(dev);

	return spi->controller->dev.of_node == args->np &&
	       spi_get_chipselect(spi, 0) == args->args[0];
}

/* Does the device tree describe a device on this chip select? */
static bool bmi_display_expected(const struct of_phandle_args *args)
{
	struct device_node *child;
	u32 cs;

	if (!of_device_is_available(args->np))
		return false;
	for_each_available_child_of_node(args->np, child) {
		if (!of_property_read_u32(child, "reg", &cs) && cs == args->args[0]) {
			of_node_put(child);
			return true;
		}
	}
	return false;
}

/* Without a device that uses CSB1 this is a plain I2C sensor. */
static int bmi_share(struct bmi088 *b)
{
	struct device *dev = NULL;
	struct of_phandle_args args;
	struct spi_controller *ctlr;
	bool expected = false;

	if (!of_parse_phandle_with_fixed_args(b->dev->of_node, "aios,csb1-shared-with", 1, 0,
					      &args)) {
		expected = bmi_display_expected(&args);
		if (expected)
			dev = bus_find_device(&spi_bus_type, NULL, &args, bmi_match_display);
		of_node_put(args.np);
	} else if (display) {
		expected = true;
		dev = bus_find_device_by_name(&spi_bus_type, NULL, display);
	}
	if (!expected)
		return 0;
	if (!dev)
		return dev_err_probe(b->dev, -EPROBE_DEFER, "waiting for the display on CSB1\n");

	b->display = to_spi_device(dev);
	ctlr = b->display->controller;
	if (shared || !ctlr->set_cs || spi_get_csgpiod(b->display, 0)) {
		put_device(dev);
		return dev_err_probe(b->dev, -EBUSY, "cannot track chip select of %s\n",
				     dev_name(dev));
	}

	/* no spi_sync() is in progress while the bus is locked */
	spi_bus_lock(ctlr);
	shared = b;
	b->set_cs = ctlr->set_cs;
	ctlr->set_cs = bmi_set_cs;
	spi_bus_unlock(ctlr);
	return devm_add_action_or_reset(b->dev, bmi_unshare, b);
}

static void bmi_pin_open_drain(int gpio, bool high)
{
	if (high)
		gpio_direction_input(gpio);
	else
		gpio_direction_output(gpio, 0);
}

/*
 * SPI mode 3 write of the soft reset command. Data changes only while the clock is low, so other
 * chips on the I2C bus see no start condition. Requesting a pin takes it from the I2C or SPI
 * controller and freeing it gives it back.
 */
static int bmi_acc_spi_reset(struct bmi088 *b)
{
	int scl = b->pin[PIN_SCL], sda = b->pin[PIN_SDA], csb = b->pin[PIN_CSB1];
	const struct gpio bus[] = {
		{ csb, GPIOF_OUT_INIT_HIGH, "bmi088-csb1" },
		{ scl, GPIOF_IN, "bmi088-scl" },
		{ sda, GPIOF_IN, "bmi088-sda" },
	};
	u16 word = ACC_SOFTRESET << 8 | SOFTRESET_CMD;
	int i, ret;

	bmi_wait_gap(b, b->read_us);
	ret = gpio_request_array(bus, ARRAY_SIZE(bus));
	if (ret)
		return ret;
	udelay(5);
	if (!gpio_get_value(scl) || !gpio_get_value(sda)) {
		ret = -EBUSY;
		goto release;
	}
	gpio_set_value(csb, 0);
	udelay(1);
	for (i = 15; i >= 0; i--) {
		bmi_pin_open_drain(scl, false);
		bmi_pin_open_drain(sda, word & BIT(i));
		udelay(2);
		bmi_pin_open_drain(scl, true);
		udelay(2);
	}
	gpio_set_value(csb, 1);
	udelay(1);
	bmi_pin_open_drain(sda, true);
	udelay(2);
release:
	gpio_free_array(bus, ARRAY_SIZE(bus));
	usleep_range(1000, 1200);
	return ret;
}

/* Bring the accelerometer back to I2C mode, if necessary, and configure it. */
static int bmi_acc_start(struct bmi088 *b)
{
	const u8 setup[][2] = {
		{ ACC_PWR_CONF, 0 },
		{ ACC_PWR_CTRL, ACC_PWR_ON },
		{ ACC_CONF, ACC_CONF_400HZ },
		{ ACC_RANGE, sensor(b, ACC)->range },
		{ ACC_INT1_IO, ACC_INT1_PUSH_PULL_HIGH },
		{ ACC_INT_MAP, ACC_INT1_DRDY },
	};
	u8 id = 0;
	int i, ret;

	ret = bmi_read(b, ACC, BMI_CHIP_ID, &id, 1);
	if (ret && gpio_is_valid(b->pin[PIN_CSB1])) {
		ret = bmi_acc_spi_reset(b);
		if (!ret)
			ret = bmi_read(b, ACC, BMI_CHIP_ID, &id, 1);
		if (!ret)
			atomic_inc(&b->recoveries);
	}
	if (!ret && id != ACC_ID)
		ret = -ENODEV;
	for (i = 0; !ret && i < ARRAY_SIZE(setup); i++) {
		ret = bmi_write(b, ACC, setup[i][0], setup[i][1]);
		/* required between writes until the accelerometer is in normal mode */
		if (setup[i][0] == ACC_PWR_CONF || setup[i][0] == ACC_PWR_CTRL)
			usleep_range(450, 550);
	}
	if (ret)
		return ret;

	b->acc_settle = SETTLE;
	clear_bit(EV_ACC, &b->events);
	WRITE_ONCE(b->acc_alive, true);
	return 0;
}

/* ---------------------------------------------------------------- data */

/* Number of gyroscope interrupts whose time stamp can be read. */
static unsigned int bmi_stamps(struct bmi088 *b)
{
	/* pairs with bmi_gyr_irq() */
	return smp_load_acquire(&b->stamp_head);
}

static void bmi_clock(struct bmi_sensor *s)
{
	ktime_t now = ktime_get();
	int period = clamp_t(s64, ktime_us_delta(now, s->irq_at), 0, 2 * PERIOD_US);

	if (abs(period - (int)PERIOD_US) < PERIOD_US / 10)
		WRITE_ONCE(s->period_us, period);
	WRITE_ONCE(s->irq_at, now);
}

static irqreturn_t bmi_acc_irq(int irq, void *data)
{
	struct bmi088 *b = data;

	WRITE_ONCE(b->acc_stamp, iio_get_time_ns(b->iio[ACC]));
	bmi_clock(sensor(b, ACC));
	set_bit(EV_ACC, &b->events);
	wake_up(&b->wq);
	return IRQ_HANDLED;
}

static bool bmi_gyr_due(struct bmi088 *b);

static irqreturn_t bmi_gyr_irq(int irq, void *data)
{
	struct bmi088 *b = data;
	unsigned int head = b->stamp_head;

	b->stamp[head % STAMPS] = iio_get_time_ns(b->iio[GYR]);
	bmi_clock(sensor(b, GYR));
	/* pairs with bmi_stamps(): the time is stored before it is counted */
	smp_store_release(&b->stamp_head, head + 1);
	if (bmi_gyr_due(b))
		wake_up(&b->wq);
	return IRQ_HANDLED;
}

static void bmi_push(struct bmi088 *b, int which, const __le16 *ch, s64 ts)
{
	struct bmi_sensor *s = sensor(b, which);
	int i;

	for (i = 0; i < 3; i++)
		WRITE_ONCE(s->last[i], (s16)le16_to_cpu(ch[i]));
	memcpy(s->scan.ch, ch, sizeof(s->scan.ch));
	if (iio_buffer_enabled(b->iio[which]))
		iio_push_to_buffers_with_timestamp(b->iio[which], &s->scan, ts);
	atomic_inc(&s->samples);
	wake_up_all(&b->fresh);
}

static void bmi_acc_sample(struct bmi088 *b)
{
	s64 ts = READ_ONCE(b->acc_stamp);
	__le16 ch[3];
	u8 t[2];

	if (bmi_read(b, ACC, ACC_DATA, ch, sizeof(ch))) {
		WRITE_ONCE(b->acc_alive, false);
		return;
	}
	if (b->acc_settle) {
		b->acc_settle--;
		return;
	}
	WRITE_ONCE(b->acc_seen, ktime_get());
	bmi_push(b, ACC, ch, ts);

	if (time_after(jiffies, b->temp_next)) {
		b->temp_next = jiffies + HZ;
		if (!bmi_read(b, ACC, ACC_TEMP, t, 2))
			WRITE_ONCE(b->temp, sign_extend32(t[0] << 3 | t[1] >> 5, 10));
	}
}

static int bmi_gyr_clear(struct bmi088 *b)
{
	int ret = bmi_write(b, GYR, GYR_FIFO_CONFIG_1, GYR_FIFO_STREAM);

	WRITE_ONCE(b->gyr_done, bmi_stamps(b));
	return ret;
}

static int bmi_gyr_ready(struct bmi088 *b)
{
	return bmi_stamps(b) - READ_ONCE(b->gyr_done);
}

/* Read up to one burst of samples; returns false if there is no point in going on. */
static bool bmi_gyr_step(struct bmi088 *b)
{
	int frame = b->read_us * 3 / 2;		/* 6 bytes instead of 4 */
	unsigned int head, first, n, i;
	ktime_t start;
	u8 status;

	bmi_wait_gap(b, b->read_us);
	head = bmi_stamps(b);
	start = ktime_get();
	if (bmi_read(b, GYR, GYR_FIFO_STATUS, &status, 1))
		return false;
	b->read_us = clamp_t(s64, ktime_us_delta(ktime_get(), start), 50, PERIOD_US / 5);

	n = status & GYR_FIFO_OVERRUN ? GYR_FIFO_DEPTH : status;
	if (bmi_stamps(b) != head)
		return true;		/* try again: a sample arrived meanwhile */
	if (!n || n > head - b->gyr_done) {
		/* the frames cannot be matched with the interrupts: start again */
		atomic_add(head - b->gyr_done, &b->gyr_lost);
		bmi_gyr_clear(b);
		return false;
	}
	first = head - n;
	atomic_add(first - b->gyr_done, &b->gyr_lost);

	/* the FIFO can also lose a frame if a sample arrives while it is being read */
	bmi_wait_gap(b, frame);
	n = min_t(int, n, clamp_t(int, (bmi_next_us(sensor(b, GYR)) - GUARD_US) / frame, 1,
				  GYR_BURST));
	if (bmi_read(b, GYR, GYR_FIFO_DATA, b->frames, n * sizeof(b->frames[0])))
		return false;
	WRITE_ONCE(b->gyr_done, first + n);
	for (i = 0; i < n; i++)
		bmi_push(b, GYR, b->frames[i], b->stamp[(first + i) % STAMPS]);
	return true;
}

/* The accelerometer's interrupt starts the transfers for both, unless it is overdue. */
static bool bmi_gyr_due(struct bmi088 *b)
{
	return bmi_gyr_ready(b) >= (int)READ_ONCE(b->watermark) + READ_ONCE(b->acc_alive);
}

static void bmi_service(struct bmi088 *b)
{
	bool more = false;

	bmi_lock_bus(b);
	do {
		if (test_and_clear_bit(EV_ACC, &b->events) && READ_ONCE(b->acc_alive))
			bmi_acc_sample(b);
		more = bmi_gyr_ready(b) >= (more ? 1 : (int)READ_ONCE(b->watermark)) &&
		       bmi_gyr_step(b);
	} while (more);
	bmi_unlock_bus(b);
}

/* Returns true if the display is being updated, so this must be tried again. */
static bool bmi_acc_recover(struct bmi088 *b)
{
	s64 quiet;
	int ret;

	bmi_lock_bus(b);
	quiet = ktime_us_delta(ktime_get(), b->cs_released);
	if (quiet < CS_QUIET_US) {
		bmi_unlock_bus(b);
		usleep_range(CS_QUIET_US - quiet, CS_QUIET_US - quiet + 50);
		return true;
	}
	ret = bmi_acc_start(b);
	bmi_unlock_bus(b);

	if (!ret)
		b->acc_fails = 0;
	else if (b->acc_fails++ == 5)
		dev_err(b->dev, "accelerometer does not answer (%d), retrying every second\n", ret);
	return false;
}

static int bmi_thread(void *data)
{
	struct bmi088 *b = data;
	long timeout;

	while (!kthread_should_stop()) {
		if (!READ_ONCE(b->running) || READ_ONCE(b->acc_alive))
			timeout = HZ;
		else
			timeout = b->acc_fails > 5 ? HZ : 1;
		wait_event_interruptible_timeout(b->wq, kthread_should_stop() ||
						 READ_ONCE(b->events) || bmi_gyr_due(b), timeout);
		clear_bit(EV_CS, &b->events);
		if (!READ_ONCE(b->running)) {
			clear_bit(EV_ACC, &b->events);
			continue;
		}
		/* first, because the display may be waiting for it; the FIFO keeps the rest */
		if (!READ_ONCE(b->acc_alive) && bmi_acc_recover(b) &&
		    bmi_gyr_ready(b) < GYR_BACKLOG)
			continue;
		bmi_service(b);
	}
	return 0;
}

static int bmi_get(struct bmi088 *b)
{
	int ret = 0;

	mutex_lock(&b->lock);
	if (!b->users) {
		bmi_lock_bus(b);
		ret = bmi_write(b, GYR, GYR_INT_CTRL, GYR_INT_DRDY);
		if (!ret)
			ret = bmi_gyr_clear(b);
		bmi_unlock_bus(b);
		if (!ret) {
			b->acc_fails = 0;
			WRITE_ONCE(b->acc_seen, ktime_get());
			WRITE_ONCE(b->acc_alive, false);
			WRITE_ONCE(b->running, true);
			wake_up(&b->wq);
		}
	}
	if (!ret)
		b->users++;
	mutex_unlock(&b->lock);
	return ret;
}

static void bmi_put(struct bmi088 *b)
{
	mutex_lock(&b->lock);
	if (!--b->users) {
		WRITE_ONCE(b->running, false);
		bmi_lock_bus(b);
		bmi_write(b, GYR, GYR_INT_CTRL, 0);
		bmi_write(b, ACC, ACC_PWR_CTRL, 0);	/* no answer in SPI mode, which is fine */
		WRITE_ONCE(b->acc_alive, false);
		bmi_unlock_bus(b);
	}
	mutex_unlock(&b->lock);
}

/* ---------------------------------------------------------------- IIO */

/* 3 6 12 24 g; 2000 1000 500 250 125 degrees/s */
static const int acc_scale[] = { 897827, 1795654, 3591309, 7182617 };
static const int gyr_scale[] = { 1065264, 532632, 266316, 133158, 66579 };

static int bmi_read_raw(struct iio_dev *iio, struct iio_chan_spec const *chan, int *val, int *val2,
			long mask)
{
	struct bmi_sensor *s = iio_priv(iio);
	struct bmi088 *b = s->b;
	bool acc = iio == b->iio[ACC];
	int ret, before;

	switch (mask) {
	case IIO_CHAN_INFO_RAW:
		ret = bmi_get(b);
		if (ret)
			return ret;
		before = atomic_read(&s->samples);
		if (!wait_event_timeout(b->fresh, atomic_read(&s->samples) != before,
					msecs_to_jiffies(300)))
			ret = -ETIMEDOUT;
		*val = chan->type == IIO_TEMP ? READ_ONCE(b->temp) :
						READ_ONCE(s->last[chan->scan_index]);
		bmi_put(b);
		return ret ?: IIO_VAL_INT;
	case IIO_CHAN_INFO_SCALE:
		if (chan->type == IIO_TEMP) {
			*val = 125;
			return IIO_VAL_INT;
		}
		*val = 0;
		*val2 = acc ? acc_scale[s->range] : gyr_scale[s->range];
		return IIO_VAL_INT_PLUS_NANO;
	case IIO_CHAN_INFO_OFFSET:
		*val = 184;		/* 23 degrees at raw 0 */
		return IIO_VAL_INT;
	case IIO_CHAN_INFO_SAMP_FREQ:
		*val = RATE_HZ;
		return IIO_VAL_INT;
	}
	return -EINVAL;
}

static int bmi_write_raw(struct iio_dev *iio, struct iio_chan_spec const *chan, int val, int val2,
			 long mask)
{
	struct bmi_sensor *s = iio_priv(iio);
	struct bmi088 *b = s->b;
	bool acc = iio == b->iio[ACC];
	const int *scale = acc ? acc_scale : gyr_scale;
	int n = acc ? ARRAY_SIZE(acc_scale) : ARRAY_SIZE(gyr_scale);
	int i, ret = 0;

	if (mask != IIO_CHAN_INFO_SCALE || val)
		return -EINVAL;
	for (i = 0; i < n && scale[i] != val2; i++)
		;
	if (i == n)
		return -EINVAL;

	bmi_lock_bus(b);
	s->range = i;
	if (acc)
		WRITE_ONCE(b->acc_alive, false);	/* the thread configures it again */
	else
		ret = bmi_write(b, GYR, GYR_RANGE, i);
	bmi_unlock_bus(b);
	return ret;
}

static int bmi_write_raw_fmt(struct iio_dev *iio, struct iio_chan_spec const *chan, long mask)
{
	return IIO_VAL_INT_PLUS_NANO;
}

static int bmi_read_avail(struct iio_dev *iio, struct iio_chan_spec const *chan, const int **vals,
			  int *type, int *length, long mask)
{
	static const int acc[] = { 0, 897827, 0, 1795654, 0, 3591309, 0, 7182617 };
	static const int gyr[] = { 0, 1065264, 0, 532632, 0, 266316, 0, 133158, 0, 66579 };
	bool is_acc = chan->type == IIO_ACCEL;

	if (mask != IIO_CHAN_INFO_SCALE)
		return -EINVAL;
	*vals = is_acc ? acc : gyr;
	*length = is_acc ? ARRAY_SIZE(acc) : ARRAY_SIZE(gyr);
	*type = IIO_VAL_INT_PLUS_NANO;
	return IIO_AVAIL_LIST;
}

static int bmi_set_watermark(struct iio_dev *iio, unsigned int val)
{
	struct bmi_sensor *s = iio_priv(iio);

	if (iio == s->b->iio[GYR])
		WRITE_ONCE(s->b->watermark, clamp_val(val, 1, 40));
	return 0;
}

static int bmi_buffer_postenable(struct iio_dev *iio)
{
	return bmi_get(((struct bmi_sensor *)iio_priv(iio))->b);
}

static int bmi_buffer_predisable(struct iio_dev *iio)
{
	bmi_put(((struct bmi_sensor *)iio_priv(iio))->b);
	return 0;
}

static const struct iio_buffer_setup_ops bmi_buffer_ops = {
	.postenable = bmi_buffer_postenable,
	.predisable = bmi_buffer_predisable,
};

static ssize_t csb1_recoveries_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct bmi_sensor *s = iio_priv(dev_to_iio_dev(dev));

	return sysfs_emit(buf, "%d\n", atomic_read(&s->b->recoveries));
}
static IIO_DEVICE_ATTR_RO(csb1_recoveries, 0);

static ssize_t samples_lost_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct bmi_sensor *s = iio_priv(dev_to_iio_dev(dev));

	return sysfs_emit(buf, "%d\n", atomic_read(&s->b->gyr_lost));
}
static IIO_DEVICE_ATTR_RO(samples_lost, 0);

static struct attribute *bmi_gyr_attrs[] = {
	&iio_dev_attr_samples_lost.dev_attr.attr,
	NULL
};

static const struct attribute_group bmi_gyr_group = { .attrs = bmi_gyr_attrs };

static struct attribute *bmi_acc_attrs[] = {
	&iio_dev_attr_csb1_recoveries.dev_attr.attr,
	NULL
};

static const struct attribute_group bmi_acc_group = { .attrs = bmi_acc_attrs };

static const struct iio_info bmi_acc_info = {
	.attrs = &bmi_acc_group,
	.read_raw = bmi_read_raw,
	.write_raw = bmi_write_raw,
	.write_raw_get_fmt = bmi_write_raw_fmt,
	.read_avail = bmi_read_avail,
};

static const struct iio_info bmi_gyr_info = {
	.attrs = &bmi_gyr_group,
	.read_raw = bmi_read_raw,
	.write_raw = bmi_write_raw,
	.write_raw_get_fmt = bmi_write_raw_fmt,
	.read_avail = bmi_read_avail,
	.hwfifo_set_watermark = bmi_set_watermark,
};

#define BMI_AXIS(_type, _axis, _index) {					\
	.type = _type,								\
	.modified = 1,								\
	.channel2 = IIO_MOD_##_axis,						\
	.info_mask_separate = BIT(IIO_CHAN_INFO_RAW),				\
	.info_mask_shared_by_type = BIT(IIO_CHAN_INFO_SCALE),			\
	.info_mask_shared_by_type_available = BIT(IIO_CHAN_INFO_SCALE),		\
	.info_mask_shared_by_all = BIT(IIO_CHAN_INFO_SAMP_FREQ),		\
	.scan_index = _index,							\
	.scan_type = {								\
		.sign = 's',							\
		.realbits = 16,							\
		.storagebits = 16,						\
		.endianness = IIO_LE,						\
	},									\
}

static const struct iio_chan_spec bmi_acc_channels[] = {
	BMI_AXIS(IIO_ACCEL, X, 0),
	BMI_AXIS(IIO_ACCEL, Y, 1),
	BMI_AXIS(IIO_ACCEL, Z, 2),
	IIO_CHAN_SOFT_TIMESTAMP(3),
	{
		.type = IIO_TEMP,
		.info_mask_separate = BIT(IIO_CHAN_INFO_RAW) | BIT(IIO_CHAN_INFO_SCALE) |
				      BIT(IIO_CHAN_INFO_OFFSET),
		.scan_index = -1,
	},
};

static const struct iio_chan_spec bmi_gyr_channels[] = {
	BMI_AXIS(IIO_ANGL_VEL, X, 0),
	BMI_AXIS(IIO_ANGL_VEL, Y, 1),
	BMI_AXIS(IIO_ANGL_VEL, Z, 2),
	IIO_CHAN_SOFT_TIMESTAMP(3),
};

/* All three axes are always read, so the core picks out the ones a user asked for. */
static const unsigned long bmi_scan_masks[] = { GENMASK(2, 0), 0 };

static int bmi_gyr_init(struct bmi088 *b)
{
	/* no soft reset: the chip resets before it acknowledges, which upsets the I2C controller */
	const u8 setup[][2] = {
		{ GYR_LPM1, 0 },
		{ GYR_RANGE, sensor(b, GYR)->range },
		{ GYR_BANDWIDTH, GYR_BW_400HZ },
		{ GYR_INT_CTRL, 0 },
		{ GYR_INT_IO, GYR_INT3_PUSH_PULL_HIGH },
		{ GYR_INT_MAP, GYR_INT3_DRDY },
	};
	u8 id = 0;
	int i, ret;

	bmi_lock_bus(b);
	ret = bmi_read(b, GYR, BMI_CHIP_ID, &id, 1);
	if (!ret && id != GYR_ID)
		ret = -ENODEV;
	for (i = 0; !ret && i < ARRAY_SIZE(setup); i++)
		ret = bmi_write(b, GYR, setup[i][0], setup[i][1]);
	bmi_unlock_bus(b);
	if (ret)
		return dev_err_probe(b->dev, ret, "gyroscope not found (id %#x)\n", id);
	return 0;
}

static void bmi_stop_thread(void *data)
{
	kthread_stop(((struct bmi088 *)data)->task);
}

static int bmi_probe(struct i2c_client *client)
{
	static const char * const names[] = { "bmi088-accel", "bmi088-gyro" };
	struct device *dev = &client->dev;
	struct bmi_sensor *s;
	struct bmi088 *b;
	int i, ret;

	b = devm_kzalloc(dev, sizeof(*b), GFP_KERNEL);
	if (!b)
		return -ENOMEM;
	b->dev = dev;
	b->adap = client->adapter;
	b->bus_ops = guard && guard->adap == b->adap ? guard->bus_ops : b->adap->lock_ops;
	b->watermark = 1;
	b->read_us = PERIOD_US / 5;
	mutex_init(&b->lock);
	init_waitqueue_head(&b->wq);
	init_waitqueue_head(&b->fresh);

	for (i = 0; i < PINS; i++) {
		b->pin[i] = pins[i];
		if (dev->of_node)
			b->pin[i] = of_get_named_gpio(dev->of_node, pin_names[i], 0);
		if (b->pin[i] == -EPROBE_DEFER)
			return -EPROBE_DEFER;
	}

	for (i = 0; i < 2; i++) {
		b->iio[i] = devm_iio_device_alloc(dev, sizeof(*s));
		if (!b->iio[i])
			return -ENOMEM;
		s = iio_priv(b->iio[i]);
		s->b = b;
		s->range = 1;		/* 6 g, 1000 dps */
		s->period_us = PERIOD_US;
		b->iio[i]->name = names[i];
		b->iio[i]->modes = INDIO_DIRECT_MODE;
		b->iio[i]->available_scan_masks = bmi_scan_masks;
		b->iio[i]->info = i == ACC ? &bmi_acc_info : &bmi_gyr_info;
		b->iio[i]->channels = i == ACC ? bmi_acc_channels : bmi_gyr_channels;
		b->iio[i]->num_channels = i == ACC ? ARRAY_SIZE(bmi_acc_channels) :
						     ARRAY_SIZE(bmi_gyr_channels);
		ret = devm_iio_kfifo_buffer_setup(dev, b->iio[i], &bmi_buffer_ops);
		if (ret)
			return ret;
	}
	sensor(b, ACC)->client = client;
	sensor(b, GYR)->client = devm_i2c_new_dummy_device(dev, client->adapter,
							   client->addr == 0x18 ? 0x68 : 0x69);
	if (IS_ERR(sensor(b, GYR)->client))
		return dev_err_probe(dev, PTR_ERR(sensor(b, GYR)->client), "gyroscope address\n");

	ret = bmi_share(b);
	if (ret)
		return ret;
	if (b->display && !gpio_is_valid(b->pin[PIN_CSB1]))
		return dev_err_probe(dev, -EINVAL, "sharing CSB1 needs its gpio\n");
	if (gpio_is_valid(b->pin[PIN_CSB1]) &&
	    (!gpio_is_valid(b->pin[PIN_SCL]) || !gpio_is_valid(b->pin[PIN_SDA])))
		return dev_err_probe(dev, -EINVAL, "csb1 needs the scl and sda gpios\n");
	ret = bmi_gyr_init(b);
	if (ret)
		return ret;

	for (i = 0; i < 2; i++) {
		int gpio = b->pin[i == ACC ? PIN_INT1 : PIN_INT3];

		ret = devm_gpio_request_one(dev, gpio, GPIOF_IN, i == ACC ? "bmi088-int1" :
									    "bmi088-int3");
		if (ret)
			return dev_err_probe(dev, ret, "interrupt pin of %s\n", names[i]);
		ret = devm_request_irq(dev, gpio_to_irq(gpio), i == ACC ? bmi_acc_irq : bmi_gyr_irq,
				       IRQF_TRIGGER_RISING, names[i], b);
		if (ret)
			return dev_err_probe(dev, ret, "interrupt of %s\n", names[i]);
	}

	b->task = kthread_run(bmi_thread, b, "bmi088");
	if (IS_ERR(b->task))
		return PTR_ERR(b->task);
	sched_set_fifo_low(b->task);
	ret = devm_add_action_or_reset(dev, bmi_stop_thread, b);
	if (ret)
		return ret;

	for (i = 0; i < 2; i++) {
		ret = devm_iio_device_register(dev, b->iio[i]);
		if (ret)
			return ret;
	}
	ret = bmi_guard(b);
	if (ret)
		return ret;
	dev_info(dev, "BMI088 ready%s%s\n", b->display ? ", CSB1 shared with " : "",
		 b->display ? dev_name(&b->display->dev) : "");
	return 0;
}

static const struct i2c_device_id bmi_id[] = {
	{ "aios-bmi088" },
	{ }
};
MODULE_DEVICE_TABLE(i2c, bmi_id);

static const struct of_device_id bmi_of_match[] = {
	{ .compatible = "aios,bmi088" },
	{ }
};
MODULE_DEVICE_TABLE(of, bmi_of_match);

static struct i2c_driver bmi_driver = {
	.driver = {
		.name = "aios-bmi088",
		.of_match_table = bmi_of_match,
	},
	.probe_new = bmi_probe,
	.id_table = bmi_id,
};
module_i2c_driver(bmi_driver);

MODULE_DESCRIPTION("BMI088 IMU whose accelerometer chip select is shared with an SPI display");
MODULE_LICENSE("GPL");
