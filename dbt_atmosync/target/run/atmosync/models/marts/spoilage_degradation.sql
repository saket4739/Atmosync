
  
    
    
    create  table main."spoilage_degradation"
    as
        -- Spoilage Degradation Curve
--
-- Models cumulative quality loss per container as a function of TIME spent
-- outside the ideal storage band for avocados (4C - 7C).
--
-- Decay is expressed per hour, not per reading. That distinction matters: a
-- per-reading penalty would mean a container sampled every 30 seconds spoils
-- sixty times faster than an identical container sampled every 30 minutes,
-- which is obviously wrong. Multiplying a per-hour rate by the actual gap
-- between consecutive readings makes the curve independent of sampling
-- frequency, so changing the sensor polling rate doesn't change the answer.
--
-- Readings further outside the band degrade faster, and humidity above 85%
-- or vibration above 3 add smaller secondary penalties.
--
-- Simplified physical model for demo purposes, not a calibrated food-science
-- formula - swap the PARAMS below for real spoilage-rate coefficients.

with params as (
    select
        4.0  as ideal_temp_low,
        7.0  as ideal_temp_high,
        0.35 as base_decay_pct_per_hour,        -- normal ripening inside the ideal band
        0.25 as temp_penalty_per_degree_hour,   -- per degree outside the band, per hour
        0.04 as humidity_penalty_per_pct_hour,  -- per % of humidity above 85, per hour
        0.10 as vibration_penalty_per_unit_hour,-- per unit of vibration above 3, per hour
        6.0  as max_gap_hours                   -- see note below
),

readings as (
    select
        s.*,
        row_number() over (
            partition by s.container_id order by s.event_timestamp
        ) as reading_seq,
        lag(s.event_timestamp) over (
            partition by s.container_id order by s.event_timestamp
        ) as prev_timestamp
    from main."stg_sensor_data" s
),

elapsed as (
    -- A container's first reading has no predecessor and so contributes no
    -- decay. Gaps are capped at max_gap_hours: if a unit drops off the
    -- network for a week we cannot claim to know what happened in between,
    -- and letting an unbounded gap through would write off the whole
    -- shipment on a single row.
    select
        r.*,
        case
            when r.prev_timestamp is null then 0.0
            else min(
                p.max_gap_hours,
                max(0.0, (julianday(r.event_timestamp) - julianday(r.prev_timestamp)) * 24.0)
            )
        end as hours_since_prev
    from readings r
    cross join params p
),

decay_per_reading as (
    select
        e.*,
        (
            p.base_decay_pct_per_hour
            + (max(0.0, p.ideal_temp_low - e.temperature_c) * p.temp_penalty_per_degree_hour)
            + (max(0.0, e.temperature_c - p.ideal_temp_high) * p.temp_penalty_per_degree_hour)
            + (max(0.0, e.humidity_pct - 85) * p.humidity_penalty_per_pct_hour)
            + (max(0.0, e.vibration_level - 3) * p.vibration_penalty_per_unit_hour)
        ) * e.hours_since_prev as decay_pct
    from elapsed e
    cross join params p
),

cumulative as (
    select
        *,
        sum(decay_pct) over (
            partition by container_id
            order by reading_seq
            rows between unbounded preceding and current row
        ) as cumulative_decay_pct
    from decay_per_reading
)

select
    id,
    container_id,
    reading_seq,
    temperature_c,
    humidity_pct,
    vibration_level,
    door_status,
    spoilage_risk_flag,
    event_timestamp,
    round(hours_since_prev, 4)     as hours_since_prev,
    round(decay_pct, 3)            as decay_pct_this_reading,
    round(cumulative_decay_pct, 2) as cumulative_decay_pct,
    round(max(0.0, 100.0 - cumulative_decay_pct), 2) as quality_remaining_pct,
    case
        when (100.0 - cumulative_decay_pct) >= 70 then 'GOOD'
        when (100.0 - cumulative_decay_pct) >= 40 then 'DEGRADING'
        else 'CRITICAL'
    end as quality_tier
from cumulative

  